# Audit against the extended specification (2026-11-28)

Status legend: **Complete** (works, tested) · **Partial** (works, gaps listed) · **Skeleton** · **Config/docs only** · **Missing**.
Written before this round of development; the "Round 2" column says what this round changed (filled in as work lands, see the end).

| Area | Status | What exists / what is missing |
|---|---|---|
| Wallet profile, PnL (FIFO, partial sells, fees), win rate, ROI, drawdown, best/worst, avg hold, trade history | Complete | `docs/wallet_intelligence.md`; unmatched sells excluded; reliability label |
| Wallet strategy classification, accumulation/distribution per wallet, behaviour change over time, anomaly detection, computed ranking | **Missing** | only provider-reported ranking existed |
| Early entry (score, no look-ahead, 1h/6h/24h, peak/worst, exits) | Partial | 15-minute horizon missing; pool-creation and first-trade times are not provided by GMGN `token info` |
| Smart-money history (stored forever, filters, timeline chart, net flow) | Complete | accumulation / distribution *label* per token missing (only net pressure) |
| Consensus (independent votes, weights, explainable) | Partial | liquidity / volume / price / holder concentration are used by the risk engine, not by the consensus score |
| Wallet clustering | Partial | evidence + confidence level; missing numeric confidence score, first/last seen, dev / insider relation |
| Token page | Partial | inspector has holders, bubble map, chart, verdict; missing FDV, buy/sell counts, liquidity/volume/holder history, comparison |
| Token lifecycle | Partial | 7 stages computed on demand; stage names differ from spec; **no stored history** |
| Risk engine | Partial | 4 groups with reasons; missing per-check items with Confirmed/Potential/Passed/Unknown, evidence, source, detection time |
| Signals + backtest | Partial | 1h/6h/24h only (no 15m / 7d); no liquidity / market cap / risk score stored at signal time; no per-chain / per-type breakdown, no false-positive rate |
| Token discovery filters | Partial | `/tokens` filters on chain, heat, liquidity, mcap, verified, text, sort; missing smart-money / consensus / lifecycle / net-inflow filters, saved filters, presets, comparison |
| Telegram bots, whitelist (roles, expiry, revoke) | Complete | encrypted tokens, levels, expiry |
| Per-bot settings (networks, alert types, min score/liquidity/volume, max risk), message history, delivery error management | **Missing** | only `last_error` on the bot |
| Alert engine | Partial | 2 rule kinds, dedupe, retry-by-not-recording; missing more kinds, cooldown, priority, history |
| Alerts needing time series (liquidity change, volume spike, holder growth, risk increase) | **Missing - data not available** | the providers do not return history for these; they need the app to snapshot them over time first |
| Multi-user: login, hashing, sessions, API keys, roles, admin, bot isolation | Complete | |
| Self-registration, plans (Free / Premium), usage limits, per-user watchlists / alerts | Partial / Missing | only the bot count is limited; the watchlist is global |
| Data infrastructure | Partial | GMGN cross-process rate limiter + ban handling, caches, permanent history; missing provider health monitor, generic retry/backoff and failover bookkeeping, per-datum confidence/completeness |
| AI layer | **Missing** | needs an LLM API key; none is configured |
| Dashboard | Partial | tabs: Hot, Smart money, Inspector, Wallets, Early, Signals, Bots, Admin, Alerts, Watchlist; missing Overview, Clusters, Lifecycle, Risk, Consensus, Alert history, AI, Settings pages |
| Tests / security | Complete | 416 tests, route-enumeration auth test, secret/log redaction |
| Docker / deployment | Partial | `Dockerfile`, `docker-compose.yml`, PostgreSQL compose; docs in `docs/deployment.md` |
| Docs | Complete | one file per subsystem + `docs/security.md` |

## Round 2 - what changed (same day)

| Area | Before | Now |
|---|---|---|
| Wallet behaviour: style, accumulation / distribution, behaviour change, anomalies, computed ranking | Missing | **Complete** (`/wallets/{a}/behavior`, `/wallets/ranking`) - labels are descriptions with evidence; thin data is reported as `insufficient_data` |
| Early entry 15m horizon | Missing | **Complete** for new entries (migration 0013). Pool-creation and first-trade times are still **not available** from GMGN |
| Token page | Partial | **Complete** for what the providers give: FDV, buy / sell counts, 17 risk checks, smart money, lifecycle + history, signals, data quality. Liquidity / volume / holder-growth **history is missing** (no provider series; the page says so) |
| Lifecycle | Partial | 8 spec stages (+ a neutral `consolidation`), changes stored by the worker |
| Risk engine | Partial | per-risk checks with confirmed / potential / passed / unknown, evidence, source, time |
| Signals | Partial | 15m and 7d horizons, context stored at signal time, per-chain / per-type stats, false-positive and rug-like rates |
| Discovery | Partial | 14 new filters, presets, saved filters, favourites, comparison |
| Bot settings, history, errors | Missing | settings, delivery history, retries with backoff, health, manual retry |
| Alert engine | Partial | 9 kinds, cooldown, priority. Kinds that need historical series remain **not implemented** (listed in `docs/telegram_platform.md`) |
| Multi-user | Partial | registration (off by default), plans, usage limits. The watchlist is still global |
| Data infrastructure | Partial | provider health, retry with backoff, DexScreener to GeckoTerminal failover, data-quality block. No queue system (the worker is a sequential stage loop) |
| AI layer | Missing | **Implemented but needs your API key**; grounded in stored data with a number checker (`docs/ai.md`); tested with a fake model only |
| Dashboard | Partial | Overview, Clusters, Lifecycle, Compare, AI, Settings pages; risk checks card in the Inspector; behaviour card and ranking in Wallets; bot settings and delivery history |
| Docker | Partial | hardened image and compose (required DB password, shared runtime volume, health check, `.dockerignore`); **not built on this machine** |
