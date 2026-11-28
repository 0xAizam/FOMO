"""Backtesting of consensus signals WITHOUT look-ahead and with explicit survivorship accounting (pure).

Rules that keep it honest:

* a signal at time ``t`` is computed with ``compute_consensus(trades, now=t)`` - only trades at or before ``t``;
  wallet weights come from ``weights_fn(wallet, t)`` (track records known at ``t``); clusters are NOT used
  (the stored clusters are built from today's data, so using them would peek);
* the entry is not the signal-time price: it is the first observed price at least ``entry_delay`` AFTER ``t``
  (you cannot buy at the instant a signal fires) and must exist within ``entry_tolerance``;
* a horizon's price is the first observation at/after ``entry + horizon`` within a tolerance; horizons that
  have not matured at ``end`` or have no observation are ``None`` - never interpolated, never extrapolated;
* every token that appears in the stored trades is replayed (dead tokens included); signals without data are
  counted as ``nodata`` and reported, and ``win_rate_floor`` shows the win rate if they all had lost;
* returns are net of a round-trip cost (slippage + fees, ``cost_pct``);
* the same replay is run on non-signal points to give a ``baseline`` so a hit rate can be judged against chance.

``prices`` are real observed trade prices (not candles): sparse for quiet tokens. That limitation is returned.
"""

from __future__ import annotations

import bisect
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from app.analyzers.consensus import LEVELS, compute_consensus

HORIZONS = {"15m": 900, "1h": 3600, "6h": 21_600, "24h": 86_400, "7d": 604_800}
PEAK_WINDOW = 86_400  # peak / worst drop are measured over the first 24 hours after the entry
SCORE_BUCKETS = ((0, 40), (40, 60), (60, 80), (80, 101))


def _first_at_or_after(series: list[tuple[float, float]], times: list[float], target: float, tolerance: float) -> tuple[float, float] | None:
    i = bisect.bisect_left(times, target)
    if i < len(series) and series[i][0] - target <= tolerance:
        return series[i]
    return None


def price_outcome(
    signal_ts: float, series: list[tuple[float, float]], end_ts: float,
    entry_delay: float = 300, entry_tolerance: float = 1800,
) -> dict[str, Any]:
    """Outcome of a signal from observed (timestamp, price) points, using only points up to ``end_ts``."""
    usable = [p for p in series if p[0] <= end_ts and p[1] > 0]
    times = [p[0] for p in usable]
    out: dict[str, Any] = {"entry_price": None, "entry_ts": None, **{f"price_{h}": None for h in HORIZONS},
                           "max_price_after": None, "min_price_after": None}
    entry = _first_at_or_after(usable, times, signal_ts + entry_delay, entry_tolerance)
    if entry is None:
        return out
    entry_ts, entry_price = entry
    out["entry_price"], out["entry_ts"] = entry_price, entry_ts
    for name, seconds in HORIZONS.items():
        if entry_ts + seconds > end_ts:
            continue  # not matured at the end of the replay
        hit = _first_at_or_after(usable, times, entry_ts + seconds, max(900.0, 0.25 * seconds))
        if hit is not None:
            out[f"price_{name}"] = hit[1]
    after = [p[1] for p in usable if entry_ts < p[0] <= min(entry_ts + PEAK_WINDOW, end_ts)]
    if after:
        out["max_price_after"], out["min_price_after"] = max(after), min(after)
    return out


def replay(
    trades_by_token: dict[str, list[dict[str, Any]]],
    start: datetime,
    end: datetime,
    window_hours: float = 24,
    min_level: str = "moderate",
    min_independent: int = 3,
    cooldown_hours: float = 6,
    weights_fn=None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Walk every token's stored trades and return (signals, baseline_points) with their detection times."""
    signals: list[dict[str, Any]] = []
    baseline: list[dict[str, Any]] = []
    floor = LEVELS.index(min_level)
    for token, trades in trades_by_token.items():
        ordered = sorted(trades, key=lambda t: t["traded_at"])
        stamps = [t["traded_at"] for t in ordered]
        last_signal = last_base = None
        for trade in ordered:
            at = trade["traded_at"]
            if trade["side"] != "buy" or not (start <= at <= end):
                continue
            lo = bisect.bisect_right(stamps, at - timedelta(hours=window_hours))
            hi = bisect.bisect_right(stamps, at)
            sliced = ordered[lo:hi]
            weights = {w: weights_fn(w, at) for w in {t["wallet"] for t in sliced}} if weights_fn else None
            result = compute_consensus(sliced, at, window_hours, weights=weights)
            point = {"token": token, "chain": trade.get("chain"), "symbol": trade.get("token_symbol"), "at": at,
                     "level": result["level"], "score": result["score"], "independent": result["independent_buyers"],
                     "weighted_votes": result["weighted_votes"]}
            is_signal = LEVELS.index(result["level"]) >= floor and result["independent_buyers"] >= min_independent
            if is_signal:
                if last_signal is None or at - last_signal >= timedelta(hours=cooldown_hours):
                    signals.append(point)
                    last_signal = at
            elif result["independent_buyers"] >= 1:
                if last_base is None or at - last_base >= timedelta(hours=cooldown_hours):
                    baseline.append(point)
                    last_base = at
    return signals, baseline


def evaluate_points(
    points: list[dict[str, Any]], series_by_token: dict[str, list[tuple[float, float]]], end: datetime,
    entry_delay: float, cost_pct: float,
) -> list[dict[str, Any]]:
    out = []
    for p in points:
        o = price_outcome(p["at"].timestamp(), series_by_token.get(p["token"], []), end.timestamp(), entry_delay)
        entry = o["entry_price"]
        row = {**p, **o}
        for name in HORIZONS:
            price = o[f"price_{name}"]
            row[f"ret_{name}"] = (price / entry - 1 - cost_pct / 100) if entry and price else None
        row["max_drawdown"] = (o["min_price_after"] / entry - 1) if entry and o["min_price_after"] else None
        row["max_gain"] = (o["max_price_after"] / entry - 1) if entry and o["max_price_after"] else None
        out.append(row)
    return out


def _stats(rows: list[dict[str, Any]], horizon: str) -> dict[str, Any]:
    key = f"ret_{horizon}"
    values = [r[key] for r in rows if r.get(key) is not None]
    n_all = len(rows)
    wins = sum(1 for v in values if v > 0)
    stats = {
        "signals": n_all, "evaluated": len(values), "nodata": n_all - len(values),
        "nodata_share": round((n_all - len(values)) / n_all, 4) if n_all else None,
        "win_rate": round(wins / len(values), 4) if values else None,
        "false_positive_rate": round((len(values) - wins) / len(values), 4) if values else None,  # net return <= 0 at this horizon
        "win_rate_floor": round(wins / n_all, 4) if n_all else None,  # survivorship bound: missing data counted as losses
        "mean_return": round(statistics.fmean(values), 4) if values else None,
        "median_return": round(statistics.median(values), 4) if values else None,
        "best": round(max(values), 4) if values else None, "worst": round(min(values), 4) if values else None,
    }
    return stats


def summarize(signals: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> dict[str, Any]:
    by_horizon = {h: _stats(signals, h) for h in HORIZONS}
    base = {h: _stats(baseline, h) for h in HORIZONS}
    lift = {}
    for h in HORIZONS:
        a, b = by_horizon[h]["win_rate"], base[h]["win_rate"]
        lift[h] = round(a - b, 4) if a is not None and b is not None else None
    by_level: dict[str, Any] = defaultdict(dict)
    for level in LEVELS[1:]:
        subset = [s for s in signals if s["level"] == level]
        if subset:
            by_level[level] = {h: _stats(subset, h) for h in HORIZONS}
    buckets = {}
    for lo, hi in SCORE_BUCKETS:
        subset = [s for s in signals if lo <= s["score"] < hi]
        if subset:
            buckets[f"{lo}-{min(hi, 100)}"] = {h: _stats(subset, h) for h in ("1h", "24h")}
    def grouped(key, default):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in signals:
            groups[str(s.get(key) or default)].append(s)
        return {name: {h: _stats(rows, h) for h in ("1h", "24h")} for name, rows in groups.items()}

    dd = [s["max_drawdown"] for s in signals if s.get("max_drawdown") is not None]
    rugs = [d for d in dd if d <= -0.8]
    return {
        "by_horizon": by_horizon, "baseline": base, "lift_vs_baseline": lift, "by_level": dict(by_level),
        "by_score_bucket": buckets, "by_chain": grouped("chain", "unknown"), "by_signal_type": grouped("kind", "consensus"),
        "median_max_drawdown": round(statistics.median(dd), 4) if dd else None,
        "rug_like_share": round(len(rugs) / len(dd), 4) if dd else None,  # signals that fell >= 80 % from the entry within 24h
    }
