from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite+aiosqlite:///./fomo.db"
    redis_url: str = "redis://localhost:6379/0"
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    # Comma-separated Telegram usernames allowed to use the bot (without @). Empty = owner chat only.
    telegram_allowed_users: str = ""
    telegram_webapp_url: str = ""  # public https URL of this dashboard: turns on the in-Telegram app (menu button and /app)
    telegram_access_contact: str = ""  # Telegram username people are told to message to get access (no @)
    fomo_base_url: str = "https://fomo.family/"
    crawl_url: str = "https://fomoapi.io/"
    crawl_leaderboard_window: str = "24h"
    crawl_leaderboard_limit: int = Field(default=10, ge=1, le=100)
    crawl_alert_limit: int = Field(default=25, ge=1, le=100)
    crawl_cache_seconds: int = Field(default=60, ge=0)
    crawl_render_timeout_seconds: float = Field(default=45, gt=0)
    crawl_respect_robots: bool = True
    browser_executable_path: str | None = None
    browser_headless: bool = True
    fomo_api_base_url: str = "https://api.fomoapi.io"
    fomo_api_key: str | None = None
    etherscan_api_key: str | None = None
    solscan_api_key: str | None = None
    cryptoapis_api_key: str | None = None
    coingecko_api_key: str | None = None
    coingecko_api_base_url: str = "https://api.coingecko.com/api/v3"
    eth_rpc_url: str | None = None
    base_rpc_url: str | None = None
    bsc_rpc_url: str | None = None
    solana_rpc_url: str | None = None
    chain_scan_enabled: bool = False
    chain_scan_lookback_blocks: int = Field(default=2000, ge=100, le=100_000)
    chain_scan_wallet_limit: int = Field(default=50, ge=1, le=500)
    chain_scan_interval_seconds: int = Field(default=60, ge=10)
    eth_daily_request_limit: int = Field(default=100_000, ge=1)
    evm_requests_per_second: int = Field(default=5, ge=1)
    solana_monthly_request_limit: int = Field(default=10_000_000, ge=1)
    solana_requests_per_second: int = Field(default=1000, ge=1)
    collection_interval_seconds: int = Field(default=300, ge=1)
    leaderboard_interval_seconds: int = Field(default=300, ge=1)
    trader_refresh_interval_seconds: int = Field(default=900, ge=1)
    trade_refresh_interval_seconds: int = Field(default=900, ge=1)
    score_interval_seconds: int = Field(default=300, ge=1)
    alert_cooldown_seconds: int = Field(default=3600, ge=1)
    max_concurrent_provider_requests: int = Field(default=8, ge=1, le=64)
    detail_collection_limit: int = Field(default=50, ge=0, le=150)
    mock_mode: bool = False
    data_provider: str = "crawl"
    log_level: str = "INFO"
    request_timeout_seconds: float = Field(default=20, gt=0)
    rate_limit_per_second: float = Field(default=1, gt=0)
    watchlist_score_threshold: float = Field(default=75, ge=0, le=100)
    watchlist_confidence_threshold: float = Field(default=70, ge=0, le=100)
    min_history_points: int = Field(default=3, ge=3)
    emerging_min_score: float = Field(default=60, ge=0, le=100)
    emerging_min_confidence: float = Field(default=60, ge=0, le=100)
    emerging_min_score_growth: float = Field(default=10, ge=0, le=100)
    emerging_lookback_days: int = Field(default=7, ge=1)
    emerging_min_history: int = Field(default=3, ge=3)
    # Whale Flow: only trades of at least this USD size enter the 24h feed.
    flow_min_usd: int = Field(default=100, ge=0)

    # Optional GMGN integration (wallet intelligence + market radar). The CLI
    # authenticates itself from GMGN_API_KEY; gmgn_enabled gates every call.
    gmgn_enabled: bool = False
    gmgn_api_key: str | None = None
    gmgn_cli_command: str = "gmgn-cli"
    gmgn_request_timeout_seconds: float = Field(default=60, gt=0)
    # Elyscan explorer API key for Elysium (holders, supply). Secret: only in the local .env.
    elyscan_api_key: str | None = None
    gmgn_enrich_interval_seconds: int = Field(default=300, ge=30)
    gmgn_market_interval_seconds: int = Field(default=60, ge=15)
    gmgn_market_cache_seconds: int = Field(default=60, ge=10)
    gmgn_wallet_limit: int = Field(default=50, ge=1, le=500)
    gmgn_wallet_batch_size: int = Field(default=10, ge=1, le=20)
    gmgn_activity_limit: int = Field(default=50, ge=1, le=200)
    gmgn_holdings_limit: int = Field(default=50, ge=1, le=200)
    gmgn_market_row_limit: int = Field(default=30, ge=1, le=100)
    gmgn_default_chain: str = "sol"
    # Wallet intelligence: which wallets are synced and how much GMGN budget it may use.
    wallet_intel_enabled: bool = True
    wallet_sync_budget: int = Field(default=4, ge=1, le=30)         # GMGN requests per worker pass
    wallet_top_active: int = Field(default=20, ge=0, le=200)        # busiest smart wallets synced in depth
    wallet_activity_pages: int = Field(default=3, ge=1, le=20)      # activity pages per wallet per pass
    wallet_profits_interval_hours: float = Field(default=6, ge=0.5)  # provider PnL snapshots (tracked/top)
    wallet_registry_profits_hours: float = Field(default=24, ge=1)   # same, for every other known wallet
    early_entry_window_hours: float = Field(default=24, gt=0, le=168)
    early_entry_budget: int = Field(default=3, ge=1, le=20)          # GMGN requests per pass for early entries
    anthropic_api_key: str | None = None  # enables the AI layer (answers are grounded in FOMO's data)
    ai_model: str = "claude-sonnet-5-5"
    ai_max_facts_chars: int = Field(default=24_000, ge=2_000, le=200_000)
    ai_questions_per_day: int = Field(default=20, ge=0, le=10_000)
    registration_enabled: bool = False  # open self-service sign-up (otherwise an administrator creates accounts)
    max_rules_per_bot: int = Field(default=20, ge=0, le=1000)
    premium_limit_multiplier: int = Field(default=10, ge=1, le=1000)
    max_saved_filters_per_user: int = Field(default=20, ge=0, le=500)
    max_favorites_per_user: int = Field(default=200, ge=0, le=5000)
    max_bots_per_user: int = Field(default=3, ge=0, le=100)  # tenant limit for role=user accounts
    bot_encryption_key: str | None = None  # Fernet key for bot tokens added in the dashboard (else a local key file)
    # Signal intelligence: stored consensus signals and their evaluation.
    signals_enabled: bool = True
    signal_min_level: str = Field(default="moderate", pattern="^(weak|moderate|strong|very_strong)$")
    signal_min_independent: int = Field(default=3, ge=1, le=20)
    signal_cooldown_hours: float = Field(default=6, ge=0, le=168)
    signal_eval_budget: int = Field(default=2, ge=1, le=20)          # GMGN candle requests per pass
    # Watchlist signals: a red candle of at least `dump` % followed by a green candle of at
    # least `pump` % (open -> close) on any of the listed timeframes.
    watch_signals_enabled: bool = True
    watch_signal_timeframes: str = "5m,15m,1h,4h"
    watch_signal_dump_pct: float = Field(default=10.0, gt=0, le=95)
    watch_signal_pump_pct: float = Field(default=10.0, gt=0, le=1000)
    # Max candle requests per worker pass (GMGN is rate limited).
    watch_signal_budget: int = Field(default=6, ge=1, le=40)

    @property
    def watch_signal_timeframe_list(self) -> list[str]:
        allowed = ("5m", "15m", "1h", "4h")
        wanted = [t.strip().lower() for t in self.watch_signal_timeframes.split(",") if t.strip()]
        return [t for t in dict.fromkeys(wanted) if t in allowed] or ["5m", "15m", "1h"]
    # Minimum seconds between background GMGN requests (interactive lookups use ~1 s).
    gmgn_background_spacing_seconds: float = Field(default=1.6, ge=1.05)
    # Watchlist: pinned tokens are re-queried on this clock (default 5 minutes).
    watchlist_interval_seconds: int = Field(default=300, ge=30)

    # ---- Token discovery (the main purpose of the app) ----
    # Comma-separated chains scanned for trending tokens and smart-money buys.
    gmgn_chains: str = "sol,bsc,base,robinhood,elysium"
    # The old FOMO leaderboard/whale pipeline is OFF by default; the app now
    # finds tokens through GMGN and public market feeds instead.
    fomo_pipeline_enabled: bool = False
    # Keyless public feeds (DexScreener boosts, GeckoTerminal trending pools).
    public_feeds_enabled: bool = True
    public_feeds_interval_seconds: int = Field(default=120, ge=30)
    smart_money_interval_seconds: int = Field(default=45, ge=15)
    smart_money_trade_limit: int = Field(default=100, ge=10, le=200)
    smart_money_window_minutes: int = Field(default=60, ge=5, le=1440)
    smart_money_min_trade_usd: float = Field(default=50, ge=0)
    smart_money_cluster_min_wallets: int = Field(default=3, ge=2)
    # 0 = keep smart-money history forever (default). A positive value prunes older rows.
    smart_money_retention_hours: int = Field(default=0, ge=0)
    # A hot token whose heat score reaches this value raises an alert.
    discovery_alert_score: float = Field(default=65, ge=0, le=100)
    discovery_min_liquidity_usd: float = Field(default=5000, ge=0)
    # Tokenized stocks / ETFs (e.g. "NVIDIA • Robinhood Token") are hidden by default.
    exclude_stocks: bool = True
    # Safety gate: honeypots / scams are removed from every list and alert. Thresholds
    # follow GMGN's own scoring card (danger column).
    safety_filter: bool = True
    safety_max_rug_ratio: float = Field(default=0.30, ge=0, le=1)
    safety_max_tax: float = Field(default=0.10, ge=0, le=1)
    safety_max_top10: float = Field(default=0.50, ge=0, le=1)
    safety_max_bundler: float = Field(default=0.50, ge=0, le=1)
    safety_max_snipers: int = Field(default=30, ge=0)
    # Hide tokens whose security could not be checked yet (GMGN chains only).
    safety_hide_unverified: bool = True
    safety_lookups_per_cycle: int = Field(default=8, ge=0, le=60)
    safety_cache_minutes: int = Field(default=30, ge=1)
    # Run Alembic migrations automatically at startup (API, worker, scripts).
    auto_migrate: bool = True
    # Copy a SQLite database to backups/ before a migration touches it (recommended).
    migration_backup: bool = True
    # API v1 access: comma-separated keys ("sha256:<hex>" digests also accepted). Empty = only
    # local (loopback) requests are accepted; set keys before exposing the API anywhere else.
    api_auth_keys: str = ""
    # Desktop app: keep the API + worker (and Telegram alerts) running after the window closes.
    keep_running_in_background: bool = False
    # Extra tickers to hide, comma-separated (e.g. "TSLA,AAPL").
    exclude_symbols: str = ""

    @property
    def chain_list(self) -> list[str]:
        allowed = {"sol", "bsc", "base", "eth", "robinhood", "arc", "stable", "elysium"}
        chains = [c.strip().lower() for c in self.gmgn_chains.split(",") if c.strip()]
        return [c for c in dict.fromkeys(chains) if c in allowed] or [self.gmgn_default_chain]

    @property
    def gmgn_chain_list(self) -> list[str]:
        """Chains GMGN itself supports (Elysium is covered by public feeds only)."""
        supported = {"sol", "bsc", "base", "eth", "robinhood", "arc", "stable"}
        return [c for c in self.chain_list if c in supported]

    # Optional logged-in fomo.family profile scraper. Reads /profile/{handle} with
    # the user's own Google account and only when explicitly enabled.
    fomo_site_enabled: bool = False
    fomo_site_base_url: str = "https://fomo.family"
    fomo_site_google_email: str | None = None
    fomo_site_google_password: str | None = None
    fomo_site_storage_dir: str = ".fomo-site-session"
    fomo_site_headless: bool = True
    fomo_site_render_timeout_seconds: float = Field(default=45, gt=0)
    fomo_site_request_delay_seconds: float = Field(default=5, ge=0)
    fomo_site_cache_seconds: int = Field(default=300, ge=0)
    fomo_site_max_pages: int = Field(default=100, ge=1, le=500)
    fomo_site_watch_handles: str = ""
    fomo_site_watch_interval_seconds: int = Field(default=3600, ge=300)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
