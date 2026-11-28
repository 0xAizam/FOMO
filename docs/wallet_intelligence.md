# Wallet Intelligence, Early Entries and the Smart-Money Timeline (Phase 1)

Everything here is computed from **real provider data that is stored permanently**. Nothing is simulated.
Where the data cannot support a number, the response says so (`reliability`, `warnings`, `null`).

## Where the data comes from

| Table | Source | Notes |
|---|---|---|
| `wallets` | smart-money / KOL feed, or tracked by you | registry + sync state (`history_complete`, cursors) |
| `wallet_trades` | `gmgn-cli portfolio activity` | every buy/sell/transfer: price, USD value, gas + dex fee, counterparty |
| `wallet_snapshots` | `portfolio profits` (1d/7d/30d/all) and `portfolio stats` (7d/30d) | **time series** of provider-reported PnL, win rate, holding time |
| `wallet_positions` | `portfolio holdings` | latest per-token position and current valuation (used for unrealized PnL) |
| `wallet_performance` | computed here | one row per wallet / window / day: the metrics' own history |
| `token_meta` | `token info` | creation time (never guessed; unknown stays unknown) |
| `early_entries` | smart-money feed + wallet trades + candles | entries and exits with what happened next |

## Sync strategy (GMGN is rate limited)

Each worker pass spends a small request budget (`WALLET_SYNC_BUDGET`, default 4) on what is most overdue.
Activity and provider PnL **alternate** so neither starves the other:

* **tracked wallets:** activity every 5 min (new trades first, then backfill older pages), stats and PnL every
  `WALLET_PROFITS_INTERVAL_HOURS`, holdings every 30 min;
* **the busiest smart wallets** (`WALLET_TOP_ACTIVE`, default 20): activity every 30 min, PnL/stats as above;
* **every other known wallet:** provider PnL in batches of 100 (one request per period) every
  `WALLET_REGISTRY_PROFITS_HOURS` (default 24).

`portfolio activity` returns about 20 rows per page, so a wallet with tens of thousands of trades is crawled
gradually and its `history_complete` stays `false` until the oldest page is reached. **A wallet's numbers are only as
complete as the stored history** and the API says exactly how complete that is.

## Computed performance (FIFO, partial sells, fees)

`app/analyzers/wallet_pnl.py` replays the stored trades in time order:

* each buy opens a lot (cost = USD value + buy fee); each sell consumes the oldest lots first, so partial sells are
  exact; fees are `gas_usd + dex_usd` from the provider;
* realized PnL of a sell = net proceeds (value − fee) of the matched part − cost of the consumed lots;
* a sell with **no recorded purchase** is excluded and counted (`unmatched_sells`); it never becomes profit;
* unrealized PnL = open lots valued at the current price from the latest holdings snapshot; tokens without a price are
  listed (`unpriced_cost_usd`) and `complete=false`, never guessed;
* windows (24h, 7d, 30d, 90d, all) count the realised events inside them but take cost from the full history;
* metrics: realized PnL, gross profit, gross loss, ROI (realized / realised cost basis), won/lost sells and win rate,
  token-level win rate, average/median hold (quantity-weighted), max drawdown of the cumulative realized curve (USD and
  % of its peak), average buy/sell size, fees, tokens closed, best/worst token, per-token average entry/exit price,
  trade counts per window;
* **reliability:** `insufficient` (< 5 realised sells or < 3 tokens closed in the window), `partial` (unmatched sells, unreadable
  trades or history not known to be complete), `complete`;
* **assessment:** `insufficient_data` / `profitable` / `unprofitable` / `mixed`. It uses realized PnL and ROI on enough
  closed positions and **never trading volume**.

Provider numbers (`gmgn_profits`, `gmgn_stats`) are shown next to the computed ones so they can be compared; they are never
mixed into the computed metrics.

## Early Entry detection and score

* A wallet's **first buy** of a token (smart-money feed or synced activity) is an *entry* when the token's creation time is
  known and the buy came within `EARLY_ENTRY_WINDOW_HOURS` (default 24) of it.
* Stored per entry: token creation time, first-buy time, delay, entry price, price after 1h / 6h / 24h, peak and
  worst price after entry, evaluation time, status (`pending` → `partial` → `complete`, or `nodata`).
* **No look-ahead:** only candles that *opened after* the entry and have *closed* by the evaluation time are used; a horizon
  is filled only once it has matured and the data actually reaches it. Unit tests inject wild future prices and assert the
  result does not change.
* **Entry score (0-100)** = 35 % timing (≤2 min = 100 … ≤24 h = 10) + 45 % outcome (60 % latest matured horizon, 40 % peak) +
  20 % worst drop after entry. It is `null` until a horizon has matured.
* **Wallet Early Entry Score:** mean of the wallet's scored entries pulled toward 50 (shrinkage, so a lucky small sample is not
  trusted), `null` below 3 scored entries, with a confidence value, hit rate and median delay. It can be evaluated *as of* a past
  time without using later entries.
* **Smart exits:** the last sell that fully closes a position (≥ $100) is recorded as an *exit*; candles after it tell whether the wallet
  sold before a ≥ 30 % drop (`exited_before_dump`), missed a ≥ 50 % rise (`exited_early_missed_gain`) or neither.

## Smart-money timeline

`GET /api/v1/tokens/{address}/smart-money-timeline?window=1h|6h|24h|7d|30d` buckets the stored smart-money/KOL trades
(5 min … 1 day per bucket): buyers, sellers, USD bought/sold, net inflow and pressure, **new entrants** (first stored buy of
the token in that bucket), **exits** (provider's full-close flag), buy clusters, and each wallet's net USD flow. Token quantities
are not stored for this feed, so balance changes are net USD flows, labelled as such. History starts when the app first saw
the token (`history_starts_at`).

## Known limits

* Wallet history depth is bounded by what `portfolio activity` paging returns and by the request budget (see `docs/providers.md`).
* Provider PnL periods are 1d/7d/30d/all; 24h and 90d exist only as computed values.
* Elysium has no wallet data; wallets on it cannot be tracked.
* The drawdown is of the **realized** curve (it ignores unrealized swings).
* Early entries need a known token creation time; very old stored trades before this feature existed are covered from the stored
  history only (the first scan bootstraps from the last 7 days).

## Settings (`.env`)

`WALLET_INTEL_ENABLED`, `WALLET_SYNC_BUDGET`, `WALLET_TOP_ACTIVE`, `WALLET_ACTIVITY_PAGES`, `WALLET_PROFITS_INTERVAL_HOURS`,
`WALLET_REGISTRY_PROFITS_HOURS`, `EARLY_ENTRY_WINDOW_HOURS`, `EARLY_ENTRY_BUDGET` (see `.env.example`).
