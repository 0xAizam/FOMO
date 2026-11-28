# Signal Intelligence (Phase 3)

## What is a signal
A **consensus signal** is stored when a token's smart-money consensus (see `docs/intelligence_engine.md`) reaches
`SIGNAL_MIN_LEVEL` (default `moderate`) with at least `SIGNAL_MIN_INDEPENDENT` (default 3) independent voters.
Rules: once per token per `SIGNAL_COOLDOWN_HOURS`; never for tokens the safety gate blocked; the entry price is the last
stored trade price and only if it is at most 60 minutes old (otherwise the signal is stored as `nodata` - no price, no claim).
Table `signals` (migration 0010). The worker scans every minute.

## What is stored with a signal (round 2)
Liquidity, market cap, risk score (from the risk engine), the buying wallets and the data sources, all captured at signal time (live GMGN context when the
worker has the client; otherwise the hot-token snapshot; unknown stays null). A token the risk engine rates `critical` gets no signal. Outcomes are filled
for **15m, 1h, 6h, 24h and 7d**: the worker evaluates continuously, short horizons with fine candles early in the signal's life and the 7d horizon with
coarse candles at the end; a stored price is never overwritten, a horizon that cannot be reached stays empty (`nodata`), and a partial signal is closed after 8 days.

## Evaluation of live signals
`evaluate_pending` reads GMGN candles after the signal (5m, 15m or 1h depending on its age) and fills the 15m / 1h / 6h / 24h / 7d prices, the peak and the worst
drop with the same no-look-ahead rules as early entries (only candles opened after the signal and already closed; a
horizon fills only once matured). A signal without usable candles after 3 days becomes `nodata`.

## Accuracy (`GET /api/v1/signals/accuracy`)
Per horizon (15m, 1h, 6h, 24h, 7d): signals, evaluated, **nodata**, win rate, **false-positive rate** (net return <= 0 at that horizon), **win_rate_floor** (signals without data counted as losses),
mean / median / best / worst return, per level, score bucket, **chain** and **signal type**, median max drawdown and `rug_like_share` (signals that fell >= 80 % within 24h). Returns are net of
`cost_pct` (default 3 % round-trip slippage + fees) and shown with the stated cost.

## Backtest (`GET /api/v1/signals/backtest`)
Replays the stored smart-money history. Bias controls (all returned in `method`):
* **no look-ahead:** each signal is computed only from trades up to its own time; wallet weights use only performance rows computed
  before it; clusters are *not* used (stored clusters are built from today's data);
* **realistic entry:** first observed price at least `entry_delay_minutes` (default 5) after the signal, within 30 minutes;
* **no interpolation:** a horizon needs a real observation at/after it within a tolerance, and it must have matured at the end of the replay;
* **no survivorship bias:** every token in the stored history is replayed (dead ones included); signals without data are counted as
  `nodata`, and `win_rate_floor` is the bound if they had all lost; if more than `max_tokens` (400) tokens exist the cut is reported;
* **baseline:** the same replay on non-signal buy points gives a baseline hit rate and the signal **lift**.

Prices are observed trade prices (smart-money feed + synced wallet trades), not candles, so quiet tokens have sparse data.

## Limits
* History is only as long as this app has been collecting (`coverage.history_days`).
* Small samples are noise; judge a rate next to `evaluated` and the lift.
* Not financial advice.

## Settings
`SIGNALS_ENABLED`, `SIGNAL_MIN_LEVEL`, `SIGNAL_MIN_INDEPENDENT`, `SIGNAL_COOLDOWN_HOURS`, `SIGNAL_EVAL_BUDGET`.
