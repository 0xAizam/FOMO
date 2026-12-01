# Good-trader database

Answers one question from stored data: **which wallets repeatedly enter before a pump and exit before a dump?**
Everything is computed from trades the app already stored; nothing is guessed and nothing is fetched at query time.

## Tables (migration `0017_trader_db_history`)

| Table | One row per | Key fields |
|---|---|---|
| `trader_positions` | closed position (FIFO per wallet + token) | entry/exit time and price, `peak_after_entry`, `min_after_exit`, `price_points`, `outcome_source` (`candles` or `observed_trades`), `pre_pump`, `pre_dump_exit`, `capture_ratio` |
| `trader_profiles` | wallet per day | `score` 0-100, `qualifies`, `positions`, `metrics` (JSON) |
| `token_snapshots` | token every >= 10 min (kept 14 days) | price, market cap, liquidity, holders, source |

## Definitions

* **pre_pump** - the price reached >= 1.5x the entry price within 24 h after entry.
* **pre_dump_exit** - after the wallet sold, the price fell to <= 0.7x the exit price within 24 h (it got out before the dump).
* **capture_ratio** - share of the move between entry and the later peak that the wallet actually realised.
* **Unknown is never "no".** A flag is only false once the 24 h window has passed and at least 3 price points exist; otherwise it is `NULL`.
* Candle extremes (from stored early-entry rows) are preferred; otherwise the prices of trades we observed are used (`outcome_source`).
* **Score** = pump 30 + dump 25 + win rate 20 + capture 15 + ROI 10, shrunk toward the population baseline so a lucky few trades cannot reach the top.
* **qualifies** = >= 8 closed positions, >= 5 with a judged entry, >= 3 with a judged exit, positive net PnL and score >= 55.

## Using it

* `GET /api/v1/traders/good?chain=&min_positions=&min_score=&qualifies_only=` - ranked list (`.csv` variant for export)
* `GET /api/v1/traders/{address}/profile` and `/positions`
* Telegram: `/good [chain]`
* The worker refreshes it every 30 minutes (15 wallets per pass); the first full pass over a large wallet set takes a while.

## Limits

Only wallets with stored trades can be judged; a sparse price history leaves outcomes unknown rather than negative. This is a
statistical filter, not a prediction. Past timing does not guarantee future results.
