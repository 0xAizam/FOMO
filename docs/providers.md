# Data providers: what they can and cannot do

Measured against the live APIs (November 2026). These limits shape what the platform can honestly claim.

## GMGN (`gmgn-cli`, one API key)

| Capability | Available | Limit |
|---|---|---|
| Trending, hot searches, new/near-graduation tokens | yes | per chain; ~30 rows per call |
| Token info, security, holders (top 100), traders | yes | holders: top 100 only; some tokens return none |
| Smart-money and KOL trades | yes | latest ~100 trades per call; history exists only because we store it |
| Wallet PnL (`portfolio profits`) | yes | periods `1d`, `7d`, `30d`, `all`; up to 100 wallets per call |
| Wallet statistics (`portfolio stats`) | yes | periods `7d`, `30d` only (no 24h / 90d) |
| Wallet activity (`portfolio activity`) | yes | cursor paging, ~20 rows per page in practice; each row has price, USD cost, gas fee, from/to address; deep history is slow to crawl |
| Wallet holdings | yes | page size max 50 |
| Candles (`market kline`) | yes | 30s, 1m, 5m, 15m, 1h, 4h, 1d; young tokens have few candles |
| Chains | sol, bsc, base, eth, robinhood, arc, stable | **Elysium is not supported** |

**Rate limit:** one key, roughly one request per second. All processes of this app share one limiter and pause when
GMGN asks them to. In a multi-user deployment every user shares this budget unless users bring their own key.

## Public feeds (no key)

* **GeckoTerminal** trending pools and **DexScreener** boosts/lookup: free, rate limited by the providers; used for
  cross-checks and contract-to-network detection. They cover Elysium (no wallet or holder data there).

## Consequences

* Wallet histories before the day we first saw a wallet can only be rebuilt as far as `portfolio activity` paging goes;
  from then on our own stored history is authoritative.
* Wallet windows: 24h / 90d are computed from stored trades; 7d / 30d / all can also be compared with GMGN's own numbers.
* Early-entry prices after 1h / 6h / 24h come from candles; for old tokens the available candle depth is the limit.
* Wallet relationships: funder and token-sender links are real on-chain facts; behavioural similarity is statistical and
  is always labelled as such with a confidence score.
* Elysium: token discovery only. No smart-money, wallet or holder analysis.

## Provider health, retries and failover (round 2)
Every call to GMGN, DexScreener and GeckoTerminal is recorded (`/api/v1/providers/health`, dashboard **🧭 Overview**): success rate, latency, failures, rate limits and
failovers; only the error TYPE is kept. The public feeds retry transport errors, 429 and 5xx up to 3 times with exponential backoff and jitter (a `Retry-After` header wins).
If DexScreener cannot identify a contract (an outage, not "not found"), the lookup **fails over to GeckoTerminal's pool search** and the failover is counted. GMGN keeps its own
cross-process rate limiter and ban handling. Token pages carry a `data_quality` block (source, age, completeness, confidence). There is no second provider for GMGN-only data
(holders, security, the smart-money feed): when GMGN is down those parts are reported as missing.
