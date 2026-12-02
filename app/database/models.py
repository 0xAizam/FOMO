from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Trader(Base):
    __tablename__ = "traders"
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(50))
    platform_trader_id: Mapped[str] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(255))
    profile_url: Mapped[str | None] = mapped_column(Text)
    wallet_address: Mapped[str | None] = mapped_column(String(255))
    wallets: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(default=True)
    snapshots: Mapped[list["TraderSnapshot"]] = relationship(cascade="all, delete-orphan")
    scores: Mapped[list["TraderScore"]] = relationship(cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("platform", "platform_trader_id"),)


class TraderSnapshot(Base):
    __tablename__ = "trader_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    trader_id: Mapped[int] = mapped_column(ForeignKey("traders.id", ondelete="CASCADE"))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rank: Mapped[int | None]
    pnl: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    roi: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    volume: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    follower_count: Mapped[int | None]
    total_trades: Mapped[int | None]
    wins: Mapped[int | None]
    losses: Mapped[int | None]
    source: Mapped[str | None] = mapped_column(String(50), default="unknown")
    __table_args__ = (
        UniqueConstraint("trader_id", "captured_at"),
        Index("ix_trader_snapshots_trader_captured", "trader_id", "captured_at"),
        Index("ix_trader_snapshots_rank_captured", "rank", "captured_at"),
    )


class Trade(Base):
    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    trader_id: Mapped[int] = mapped_column(ForeignKey("traders.id", ondelete="CASCADE"))
    platform_trade_id: Mapped[str | None] = mapped_column(String(255))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    token_address: Mapped[str | None] = mapped_column(String(255))
    chain: Mapped[str | None] = mapped_column(String(100))
    side: Mapped[str | None] = mapped_column(String(20))
    size_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    price: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(30, 12))
    status: Mapped[str | None] = mapped_column(String(20))
    realized_pnl_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    unrealized_pnl_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    holding_duration_seconds: Mapped[int | None]
    transaction_hash: Mapped[str | None] = mapped_column(String(255))
    trade_key: Mapped[str | None] = mapped_column(String(500))
    __table_args__ = (
        UniqueConstraint("trader_id", "platform_trade_id"),
        Index("ix_trades_trader_executed", "trader_id", "executed_at"),
        Index("uq_trades_trade_key", "trade_key", unique=True),
    )


class BalanceSnapshot(Base):
    __tablename__ = "balance_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    trader_id: Mapped[int] = mapped_column(ForeignKey("traders.id", ondelete="CASCADE"))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    token_address: Mapped[str | None] = mapped_column(String(255))
    chain: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(30, 12))
    value_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    balance_key: Mapped[str] = mapped_column(String(600), unique=True)
    __table_args__ = (Index("ix_balances_trader_captured", "trader_id", "captured_at"),)


class CollectionRun(Base):
    __tablename__ = "collection_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(30))
    traders_seen: Mapped[int] = mapped_column(default=0)
    trades_seen: Mapped[int] = mapped_column(default=0)
    errors: Mapped[list | None] = mapped_column(JSON)
    duration_ms: Mapped[int | None]


class TraderScore(Base):
    __tablename__ = "trader_scores"
    id: Mapped[int] = mapped_column(primary_key=True)
    trader_id: Mapped[int] = mapped_column(ForeignKey("traders.id", ondelete="CASCADE"))
    calculated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consistency_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    win_rate_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    risk_adjusted_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    early_entry_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    trade_quality_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    activity_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    whale_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    score_confidence: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    classification: Mapped[str | None] = mapped_column(String(40))
    __table_args__ = (Index("ix_trader_scores_trader_calculated", "trader_id", "calculated_at"),)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    trader_id: Mapped[int | None] = mapped_column(ForeignKey("traders.id", ondelete="SET NULL"))
    alert_type: Mapped[str] = mapped_column(String(80))
    event_key: Mapped[str] = mapped_column(String(255), unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WatchlistItem(Base):
    """A token the user pinned for 5-minute re-checks.

    Rows are keyed by (chain, address); the latest snapshot of each is cached
    into `payload` whenever the worker refreshes the watchlist so the UI can
    render instantly even between refreshes.
    """

    __tablename__ = "watchlist"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(80))
    symbol: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    __table_args__ = (UniqueConstraint("chain", "address", name="uq_watchlist_chain_address"),)


class SmartMoneyTrade(Base):
    """One buy/sell by a GMGN-tagged smart-money or KOL wallet."""

    __tablename__ = "smart_money_trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    trade_key: Mapped[str] = mapped_column(String(400), unique=True)
    chain: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(20))  # smartmoney | kol
    wallet: Mapped[str] = mapped_column(String(120))
    wallet_name: Mapped[str | None] = mapped_column(String(255))
    wallet_tags: Mapped[list | None] = mapped_column(JSON)
    side: Mapped[str] = mapped_column(String(10))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    launchpad: Mapped[str | None] = mapped_column(String(60))
    amount_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(30, 12))
    buy_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    is_open_or_close: Mapped[int | None]
    tx_hash: Mapped[str | None] = mapped_column(String(200))
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_smt_chain_traded", "chain", "traded_at"),
        Index("ix_smt_token", "chain", "token_address", "traded_at"),
    )


class Wallet(Base):
    """A wallet we follow: discovered through smart-money trades or tracked by the user."""

    __tablename__ = "wallets"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(120))
    name: Mapped[str | None] = mapped_column(String(255))
    tags: Mapped[list | None] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(20), default="smartmoney")
    tracked: Mapped[bool] = mapped_column(default=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_trade_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    funded_by: Mapped[str | None] = mapped_column(String(120))
    created_on_chain_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_profits_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_stats_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_activity_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_holdings_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history_newest_ts: Mapped[int | None]
    history_oldest_ts: Mapped[int | None]
    history_complete: Mapped[bool] = mapped_column(default=False)
    activity_cursor: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("chain", "address", name="uq_wallets_chain_address"),
        Index("ix_wallets_tracked", "tracked"),
        Index("ix_wallets_last_seen", "last_seen_at"),
    )


class WalletTrade(Base):
    """One on-chain wallet event from the provider activity feed (permanent history)."""

    __tablename__ = "wallet_trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    trade_key: Mapped[str] = mapped_column(String(500), unique=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    side: Mapped[str] = mapped_column(String(20))  # buy | sell | transfer_in | transfer_out
    token_amount: Mapped[Decimal | None] = mapped_column(Numeric(40, 12))
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    usd_value: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    fee_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    counterparty: Mapped[str | None] = mapped_column(String(120))
    tx_hash: Mapped[str | None] = mapped_column(String(200))
    launchpad: Mapped[str | None] = mapped_column(String(60))
    source: Mapped[str] = mapped_column(String(20), default="gmgn_activity")
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_wt_wallet_time", "chain", "wallet", "traded_at"),
        Index("ix_wt_token_time", "chain", "token_address", "traded_at"),
    )


class WalletSnapshot(Base):
    """Provider-reported performance of a wallet at a point in time (time series)."""

    __tablename__ = "wallet_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period: Mapped[str] = mapped_column(String(8))  # 1d | 7d | 30d | all
    source: Mapped[str] = mapped_column(String(20))  # gmgn_profits | gmgn_stats
    realized_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    realized_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    unrealized_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    total_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    total_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    buys: Mapped[int | None]
    sells: Mapped[int | None]
    win_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 6))
    token_count: Mapped[int | None]
    avg_holding_seconds: Mapped[int | None]
    raw: Mapped[dict | None] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("chain", "wallet", "period", "source", "captured_at", name="uq_wallet_snapshot"),
        Index("ix_ws_wallet_period_time", "chain", "wallet", "period", "captured_at"),
    )


class WalletPosition(Base):
    """Latest provider-reported position per (wallet, token): balance, cost, realized/unrealized PnL."""

    __tablename__ = "wallet_positions"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    balance: Mapped[Decimal | None] = mapped_column(Numeric(40, 12))
    usd_value: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    bought_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    sold_income_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    realized_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    unrealized_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    total_profit_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    buys: Mapped[int | None]
    sells: Mapped[int | None]
    start_holding_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_holding_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint("chain", "wallet", "token_address", name="uq_wallet_position"),
        Index("ix_wp_wallet", "chain", "wallet"),
    )


class TokenMeta(Base):
    """Facts about a token that do not change (creation time) or change slowly."""

    __tablename__ = "token_meta"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(120))
    symbol: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("chain", "address", name="uq_token_meta"),)


class EarlyEntry(Base):
    """A wallet buying a young token (kind=entry) or selling one (kind=exit) and what happened next."""

    __tablename__ = "early_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # entry | exit
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    token_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delay_seconds: Mapped[int | None]
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    usd_size: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    price_15m: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_1h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_6h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_24h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    max_price_after: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    min_price_after: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    evaluated_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | partial | complete
    score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint("kind", "chain", "wallet", "token_address", "event_at", name="uq_early_entry"),
        Index("ix_ee_wallet", "chain", "wallet", "event_at"),
        Index("ix_ee_token", "chain", "token_address"),
        Index("ix_ee_status", "status"),
    )


class WalletPerformance(Base):
    """Computed performance of a wallet per window, one row per day (history of the metrics)."""

    __tablename__ = "wallet_performance"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    window: Mapped[str] = mapped_column(String(8))  # 24h | 7d | 30d | 90d | all
    computed_on: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD (UTC)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reliability: Mapped[str] = mapped_column(String(15))  # complete | partial | insufficient
    metrics: Mapped[dict] = mapped_column(JSON)
    coverage: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        UniqueConstraint("chain", "wallet", "window", "computed_on", name="uq_wallet_performance_day"),
        Index("ix_wperf_wallet", "chain", "wallet", "window", "computed_at"),
    )


class WalletCluster(Base):
    """A group of wallets that probably act together (evidence stored; rebuilt periodically)."""

    __tablename__ = "wallet_clusters"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    key: Mapped[str] = mapped_column(String(24))
    size: Mapped[int]
    confidence: Mapped[str] = mapped_column(String(10))  # high | medium | low
    evidence: Mapped[list | None] = mapped_column(JSON)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("chain", "key", name="uq_wallet_cluster_key"), Index("ix_wc_chain", "chain"))


class WalletClusterMember(Base):
    __tablename__ = "wallet_cluster_members"
    id: Mapped[int] = mapped_column(primary_key=True)
    cluster_id: Mapped[int]
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    __table_args__ = (UniqueConstraint("chain", "wallet", name="uq_wallet_cluster_member"), Index("ix_wcm_cluster", "cluster_id"))


class Signal(Base):
    """A stored consensus signal and, once horizons mature, what the price did after it."""

    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(primary_key=True)
    signal_key: Mapped[str] = mapped_column(String(300), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="consensus")
    chain: Mapped[str] = mapped_column(String(20))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    level: Mapped[str] = mapped_column(String(15))
    score: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    independent_buyers: Mapped[int]
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    entry_price_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_15m: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_1h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_6h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_24h: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_7d: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    liquidity_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 6))
    market_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 6))
    risk_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    wallets: Mapped[list | None] = mapped_column(JSON)
    data_sources: Mapped[list | None] = mapped_column(JSON)
    max_price_after: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    min_price_after: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    evaluated_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | partial | complete | nodata
    payload: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index("ix_signals_token", "chain", "token_address", "detected_at"),
        Index("ix_signals_detected", "detected_at"),
        Index("ix_signals_status", "status"),
    )


class Bot(Base):
    """A Telegram bot added by the operator. The token is stored encrypted, never in clear."""

    __tablename__ = "bots"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    token_encrypted: Mapped[str] = mapped_column(Text)
    token_fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    username: Mapped[str | None] = mapped_column(String(80))
    owner_user_id: Mapped[int | None]  # tenant owner (None = the local owner / platform)
    settings: Mapped[dict | None] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(default=True)
    last_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BotUser(Base):
    """Whitelist entry of one bot: access level and optional expiry."""

    __tablename__ = "bot_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    bot_id: Mapped[int]
    username: Mapped[str | None] = mapped_column(String(64))
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    chat_id: Mapped[int | None] = mapped_column(BigInteger)
    level: Mapped[str] = mapped_column(String(10), default="viewer")  # viewer | trader | admin
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    muted: Mapped[bool] = mapped_column(default=False)
    prefs: Mapped[dict | None] = mapped_column(JSON)  # quiet hours, max alerts per hour
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("bot_id", "username", name="uq_bot_user_name"), Index("ix_bot_users_bot", "bot_id"))


class AlertRule(Base):
    """What a bot (or one of its users) wants to be told about."""

    __tablename__ = "alert_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    bot_id: Mapped[int]
    bot_user_id: Mapped[int | None]  # None = every user of the bot
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(30))
    params: Mapped[dict | None] = mapped_column(JSON)
    priority: Mapped[str] = mapped_column(String(8), default="normal")  # low | normal | high
    cooldown_minutes: Mapped[int] = mapped_column(default=0)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_alert_rules_bot", "bot_id"),)


class AlertDelivery(Base):
    """Which event was already delivered to whom (prevents duplicates)."""

    __tablename__ = "alert_deliveries"
    id: Mapped[int] = mapped_column(primary_key=True)
    rule_id: Mapped[int]
    bot_user_id: Mapped[int]
    dedupe_key: Mapped[str] = mapped_column(String(200))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # first attempt
    status: Mapped[str] = mapped_column(String(10), default="sent")  # sent | failed | dead | suppressed
    attempts: Mapped[int] = mapped_column(default=1)
    last_error: Mapped[str | None] = mapped_column(String(300))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str | None] = mapped_column(String(160))
    kind: Mapped[str | None] = mapped_column(String(30))
    priority: Mapped[str | None] = mapped_column(String(8))
    text: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("rule_id", "bot_user_id", "dedupe_key", name="uq_alert_delivery"),)


class User(Base):
    """An account of the multi-user product (the local owner is not an account)."""

    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(10), default="user")  # user | admin
    plan: Mapped[str] = mapped_column(String(10), default="free")  # free | premium
    disabled: Mapped[bool] = mapped_column(default=False)
    failed_logins: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthToken(Base):
    """A login session or API key. Only the SHA-256 of the secret is stored."""

    __tablename__ = "auth_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    kind: Mapped[str] = mapped_column(String(10))  # session | api
    name: Mapped[str | None] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (Index("ix_auth_tokens_user", "user_id"),)


class AuditLog(Base):
    """Who did what (never contains secrets)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str | None] = mapped_column(String(120))
    ip: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(String(300))
    __table_args__ = (Index("ix_audit_at", "at"),)


class TokenLifecycleEvent(Base):
    """A change of a token's lifecycle stage (the history of its path)."""

    __tablename__ = "token_lifecycle_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    stage: Mapped[str] = mapped_column(String(30))
    previous_stage: Mapped[str | None] = mapped_column(String(30))
    confidence: Mapped[str] = mapped_column(String(10))
    evidence: Mapped[list | None] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_tle_token", "chain", "token_address", "at"),)


class SavedFilter(Base):
    """A named set of token-discovery filters (owner_user_id None = the local owner)."""

    __tablename__ = "saved_filters"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_user_id: Mapped[int | None]
    name: Mapped[str] = mapped_column(String(80))
    params: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_saved_filters_owner", "owner_user_id"),)


class FavoriteToken(Base):
    __tablename__ = "favorite_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_user_id: Mapped[int | None]
    chain: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(120))
    symbol: Mapped[str | None] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_favorites_owner", "owner_user_id"),)


class TraderPosition(Base):
    """One CLOSED position of a wallet (first buy ... last sell of a token) with what the price did around it."""

    __tablename__ = "trader_positions"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    proceeds_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    pnl_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    roi: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    hold_seconds: Mapped[int | None]
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    peak_after_entry: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    min_after_exit: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    price_points: Mapped[int | None]
    outcome_source: Mapped[str | None] = mapped_column(String(20))  # candles | observed_trades | None (unknown)
    pre_pump: Mapped[bool | None]       # None = unknown (never False just because data is missing)
    pre_dump_exit: Mapped[bool | None]
    capture_ratio: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("chain", "wallet", "token_address", "opened_at", name="uq_trader_position"),
        Index("ix_tp_wallet", "chain", "wallet", "closed_at"),
    )


class TraderProfile(Base):
    """Daily snapshot of how well a wallet times its trades (history of the score, safe to query as-of)."""

    __tablename__ = "trader_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    wallet: Mapped[str] = mapped_column(String(120))
    computed_on: Mapped[str] = mapped_column(String(10))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    qualifies: Mapped[bool] = mapped_column(default=False)
    positions: Mapped[int] = mapped_column(default=0)
    metrics: Mapped[dict | None] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("chain", "wallet", "computed_on", name="uq_trader_profile_day"), Index("ix_tprof_score", "computed_on", "score"))


class TokenSnapshot(Base):
    """Price / liquidity / volume / holders of a token over time (collected by the worker; the providers keep no history)."""

    __tablename__ = "token_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    token_address: Mapped[str] = mapped_column(String(120))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    market_cap_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 6))
    liquidity_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 6))
    volume_usd: Mapped[Decimal | None] = mapped_column(Numeric(28, 6))
    holders: Mapped[int | None]
    source: Mapped[str | None] = mapped_column(String(20))
    __table_args__ = (Index("ix_ts_token", "chain", "token_address", "at"),)


class ChainTrade(Base):
    """One DEX trade of a wallet on a chain without GMGN data (Elysium), from GeckoTerminal's per-pool trade feed."""

    __tablename__ = "chain_trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[str] = mapped_column(String(200), unique=True)
    chain: Mapped[str] = mapped_column(String(20))
    pool: Mapped[str] = mapped_column(String(80))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(60))
    wallet: Mapped[str] = mapped_column(String(80))
    side: Mapped[str] = mapped_column(String(4))  # buy | sell (of token_address)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(38, 12))
    amount_usd: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    price_usd: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    block: Mapped[int | None] = mapped_column(BigInteger)
    tx_hash: Mapped[str | None] = mapped_column(String(80))
    traded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_ct_token", "chain", "token_address", "traded_at"),
        Index("ix_ct_wallet", "chain", "wallet", "traded_at"),
    )


class FeedSnapshot(Base):
    """Latest computed feed (e.g. hot tokens) shared between worker and API."""

    __tablename__ = "feed_snapshots"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[dict | list | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


AlertEvent = Alert


class Pick(Base):
    """A token the radar recommends: entry, targets, stop, the evidence behind it and - once closed - what happened and what was learned."""

    __tablename__ = "picks"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    token_address: Mapped[str] = mapped_column(String(120))
    token_symbol: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    score: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    entry_price: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    target1: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    target2: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    stop: Mapped[Decimal] = mapped_column(Numeric(38, 18))
    horizon_hours: Mapped[int] = mapped_column(default=48)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | closed
    result: Mapped[str | None] = mapped_column(String(10))  # target1 | target2 | stopped | expired | nodata
    win: Mapped[bool | None] = mapped_column()
    realised_return: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    max_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    min_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    final_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evaluated_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    features: Mapped[dict | None] = mapped_column(JSON)  # every input the score used, frozen at pick time
    contributions: Mapped[list | None] = mapped_column(JSON)
    reasons: Mapped[list | None] = mapped_column(JSON)
    lesson: Mapped[list | None] = mapped_column(JSON)
    story: Mapped[dict | None] = mapped_column(JSON)  # post-mortem written when the pick closes
    model_version: Mapped[int] = mapped_column(default=0)
    __table_args__ = (Index("ix_picks_token", "chain", "token_address", "created_at"), Index("ix_picks_status", "status"))


class HypePost(Base):
    """An X (Twitter) post about a token that someone asked the app to follow, with its engagement sampled over time."""

    __tablename__ = "hype_posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    chain: Mapped[str] = mapped_column(String(20))
    token_address: Mapped[str] = mapped_column(String(120))
    tweet_id: Mapped[str] = mapped_column(String(32), unique=True)
    author: Mapped[str | None] = mapped_column(String(60))
    text: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    likes: Mapped[int | None]
    replies: Mapped[int | None]
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    samples: Mapped[list | None] = mapped_column(JSON)  # [{"t": iso, "likes": n, "replies": n}]
    status: Mapped[str] = mapped_column(String(12), default="ok")  # ok | unavailable
    __table_args__ = (Index("ix_hype_posts_token", "chain", "token_address"),)
