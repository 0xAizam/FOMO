# Database and migrations

## The rule

**Alembic migrations are the only way the schema changes.** The application never calls
`Base.metadata.create_all`; the API, the worker and the scripts call `ensure_schema()` at startup, which
upgrades the database to the head revision (`AUTO_MIGRATE=true`, the default). Several processes starting
together are safe: a lock file serialises them and later ones find the database already up to date.

* Existing data is never dropped. Migrations only create tables/columns/indexes, each one guarded so it is
  safe on databases that were originally created by the old `create_all` startup.
* **Automatic backup:** before upgrading a SQLite database that already holds data, a consistent copy is
  written to `backups/` (`fomo-before-<revision>-<time>.db`; the newest three are kept).
* A failed migration stops the program with the real error instead of running on a half-upgraded schema.
* Tests run against a throwaway database (`.pytest-fomo.db`); they never touch your real one.

## Commands

```text
alembic current                  # which revision the database is at
alembic upgrade head             # upgrade by hand (needs the same DATABASE_URL as the app)
alembic downgrade -1             # step back one revision (rarely needed; take a backup first)
```

Offline SQL generation (`--sql`) is not supported because the guarded migrations inspect the live database.

## Writing a migration

1. Change `app/database/models.py`.
2. Add `alembic/versions/000N_short_name.py` with `down_revision` set to the current head.
3. Make it idempotent: check `sa.inspect(op.get_bind())` before creating a table/column and use
   `if_not_exists=True` for indexes.
4. `tests/unit/test_migrations.py` fails if the migrated schema (tables, columns, indexes) differs from the
   models, if a legacy `create_all` database cannot be upgraded, or if a downgrade/upgrade round trip breaks.

## Revisions

| Revision | What it does |
|---|---|
| `0001_initial` | frozen original tables (traders, trader_snapshots, trades, trader_scores, alerts) - created only if missing |
| `0002_score_history_index` | index on trader_scores |
| `0003_live_pipeline` | trade/snapshot columns, balance_snapshots, collection_runs |
| `0004_snapshot_indexes` | snapshot indexes |
| `0005_trader_wallets` | `traders.wallets` |
| `0006_smart_money_trades` | smart_money_trades, feed_snapshots |
| `0007_watchlist` | watchlist (previously created only by `create_all`) |
| `0008_wallet_intelligence` | wallets, wallet_trades, wallet_snapshots, wallet_positions, token_meta, early_entries, wallet_performance |
| `0009_wallet_clusters` | wallet_clusters, wallet_cluster_members |
| `0010_signals` | signals |
| `0011_bot_platform` | bots (encrypted tokens), bot_users, alert_rules, alert_deliveries |
| `0012_accounts` | users, auth_tokens (hashed), audit_log, bots.owner_user_id |
| `0013_horizons_lifecycle` | early_entries.price_15m; signals 15m / 7d prices + liquidity, market cap, risk score, wallets, data sources; token_lifecycle_events |
| `0014_discovery_user_data` | saved_filters, favorite_tokens |
| `0015_bot_alert_engine` | bots.settings; alert_rules priority + cooldown; alert_deliveries status, attempts, error, retry time, subject, kind, priority, text |
| `0016_user_plan` | users.plan (free / premium) |

History note: `0001_initial` used to run `create_all` with the *current* models, which made every later revision
fail on a fresh database (`duplicate column name`). It was rewritten as a frozen baseline; databases already at any
revision upgrade normally.

## Retention

Smart-money trades are kept **forever** by default (`SMART_MONEY_RETENTION_HOURS=0`) so history survives changes in
external APIs. Set a positive number of hours to prune older rows. Measured on this project: about 10-12 thousand
trades/day (roughly 3 MB/day) with four GMGN chains.

## Migration 0017

Adds `trader_positions`, `trader_profiles`, `token_snapshots` and `bot_users.prefs` (see `trader_database.md`).
