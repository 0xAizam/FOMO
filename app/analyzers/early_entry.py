"""Early-entry and smart-exit evaluation (pure functions, no I/O, no look-ahead).

An *entry* is a wallet's first buy of a token within ``EARLY_WINDOW_SECONDS`` of the token's creation.
Its outcome is judged only with candles that happened AFTER the entry and, for a given evaluation time
``now``, only with horizons that have already matured: nothing from the future is ever used.

Candles are dicts ``{t (open time, s), o, h, l, c, v}`` with a known resolution in seconds.
"""

from __future__ import annotations

import statistics
from typing import Any

HORIZONS = {"15m": 900, "1h": 3600, "6h": 21_600, "24h": 86_400}
SIGNAL_HORIZONS = {"15m": 900, "1h": 3600, "6h": 21_600, "24h": 86_400, "7d": 604_800}
EARLY_WINDOW_SECONDS = 24 * 3600
MIN_ENTRIES_FOR_WALLET_SCORE = 3
SHRINKAGE_PRIOR = 50.0
SHRINKAGE_WEIGHT = 3  # a wallet with few entries is pulled toward 50 instead of trusted


def is_early(token_created_at: float | None, first_buy_at: float, window: int = EARLY_WINDOW_SECONDS) -> bool:
    """Early only if the creation time is KNOWN and the buy came after it within the window."""
    if token_created_at is None:
        return False
    return 0 <= first_buy_at - token_created_at <= window


def evaluate_outcome(
    entry_ts: float, entry_price: float, candles: list[dict[str, float]], now: float, resolution: int,
    horizons: dict[str, int] | None = None, peak_window: int | None = None,
) -> dict[str, Any]:
    """What the price did after the entry, using only information available at ``now``.

    * a candle counts only if it OPENED at/after the entry (the entry candle itself also contains
      prices from before the entry) and has already CLOSED at ``now``;
    * ``price_Xh`` is the close of the last candle ending at or before entry + X, and only if that
      horizon has matured and the data reaches it;
    * ``max_price_after`` / ``min_price_after`` span the candles inside the first 24 hours.
    """
    horizons = horizons or HORIZONS
    last = max(horizons.values())
    usable = [c for c in candles if c["t"] >= entry_ts and c["t"] + resolution <= now]
    usable.sort(key=lambda c: c["t"])
    result: dict[str, Any] = {
        **{f"price_{h}": None for h in horizons}, "max_price_after": None, "min_price_after": None,
        "evaluated_through": None, "status": "pending", "candles_used": 0,
    }
    if not usable or entry_price <= 0:
        return result
    within_day = [c for c in usable if c["t"] + resolution <= entry_ts + (peak_window or last)]
    if within_day:
        result["max_price_after"] = max(c["h"] for c in within_day)
        result["min_price_after"] = min(c["l"] for c in within_day)
    matured = 0
    for name, seconds in horizons.items():
        horizon_end = entry_ts + seconds
        if horizon_end > now:
            continue  # not matured yet: never peek
        upto = [c for c in usable if c["t"] + resolution <= horizon_end]
        # require the data to actually reach (almost) the horizon, otherwise leave it unknown
        if upto and horizon_end - (upto[-1]["t"] + resolution) <= max(resolution, 0.1 * seconds):
            result[f"price_{name}"] = upto[-1]["c"]
            matured += 1
    result["evaluated_through"] = usable[-1]["t"] + resolution
    result["candles_used"] = len(usable)
    result["status"] = "complete" if matured == len(horizons) else ("partial" if matured else "pending")
    return result


def _ret(price: float | None, entry: float) -> float | None:
    return price / entry - 1 if price is not None and entry > 0 else None


def _timing_score(delay_seconds: float) -> float:
    for limit, score in ((120, 100), (600, 90), (1800, 75), (3600, 60), (3 * 3600, 40), (6 * 3600, 25), (24 * 3600, 10)):
        if delay_seconds <= limit:
            return float(score)
    return 0.0


def _return_score(ret: float | None) -> float | None:
    if ret is None:
        return None
    for floor, score in ((2.0, 100), (1.0, 85), (0.5, 70), (0.2, 55), (0.0, 35), (-0.2, 20)):
        if ret >= floor:
            return float(score)
    return 0.0


def _drawdown_score(drawdown: float | None) -> float | None:
    if drawdown is None:
        return None
    for floor, score in ((-0.10, 100), (-0.25, 75), (-0.50, 45), (-0.75, 20)):
        if drawdown >= floor:
            return float(score)
    return 0.0


def entry_score(delay_seconds: float, entry_price: float, outcome: dict[str, Any]) -> float | None:
    """0-100: 35% how early, 45% what the price did (latest matured horizon 60%, peak 40%), 20% worst drop.

    ``None`` until at least one horizon has matured (no score from the future)."""
    horizons = [outcome.get(f"price_{h}") for h in HORIZONS]
    latest = next((p for p in reversed(horizons) if p is not None), None)
    if latest is None:
        return None
    latest_score = _return_score(_ret(latest, entry_price))
    peak_score = _return_score(_ret(outcome.get("max_price_after"), entry_price))
    outcome_score = 0.6 * latest_score + 0.4 * (peak_score if peak_score is not None else latest_score)
    dd = _drawdown_score(_ret(outcome.get("min_price_after"), entry_price))
    dd = dd if dd is not None else 50.0
    return round(0.35 * _timing_score(delay_seconds) + 0.45 * outcome_score + 0.20 * dd, 2)


def evaluate_exit(
    exit_ts: float, exit_price: float, candles: list[dict[str, float]], now: float, resolution: int,
) -> dict[str, Any]:
    """Did the wallet sell before a drop? Same no-look-ahead rules as entries (price AFTER the exit)."""
    base = evaluate_outcome(exit_ts, exit_price, candles, now, resolution)
    if base["min_price_after"] is None or exit_price <= 0:
        return {**base, "label": "unknown", "score": None}
    drop = base["min_price_after"] / exit_price - 1
    rise = base["max_price_after"] / exit_price - 1
    matured = base["status"] != "pending"
    if drop <= -0.30:
        label = "exited_before_dump"
    elif rise >= 0.50:
        label = "exited_early_missed_gain"
    else:
        label = "neutral"
    score = None
    if matured:
        score = 100.0 if drop <= -0.50 else 80.0 if drop <= -0.30 else 60.0 if drop <= -0.15 else 45.0 if drop <= 0 else 40.0
        if rise >= 0.50:
            score -= 30.0
        score = max(score, 0.0)
    return {**base, "label": label, "score": score, "drop_after_pct": round(drop, 4), "rise_after_pct": round(rise, 4)}


def wallet_early_score(entries: list[dict[str, Any]], as_of: float | None = None) -> dict[str, Any]:
    """Wallet-level Early Entry Score (0-100) from its evaluated entries.

    Only entries that already have a score (a matured horizon) and happened at or before ``as_of`` count.
    A small sample is shrunk toward 50, and fewer than three entries gives no score at all.
    """
    scored = [e for e in entries if e.get("score") is not None and (as_of is None or e["event_at"] <= as_of)]
    result: dict[str, Any] = {"entries_scored": len(scored), "score": None, "confidence": 0.0, "hit_rate": None,
                              "median_delay_seconds": None, "note": None}
    if len(scored) < MIN_ENTRIES_FOR_WALLET_SCORE:
        result["note"] = f"need at least {MIN_ENTRIES_FOR_WALLET_SCORE} scored early entries"
        return result
    scores = [float(e["score"]) for e in scored]
    n = len(scores)
    result["score"] = round((sum(scores) + SHRINKAGE_PRIOR * SHRINKAGE_WEIGHT) / (n + SHRINKAGE_WEIGHT), 2)
    result["confidence"] = round(min(1.0, n / 10), 2)
    hits = 0
    for e in scored:
        latest = next((e.get(f"price_{h}") for h in reversed(list(HORIZONS)) if e.get(f"price_{h}") is not None), None)
        peak = _ret(e.get("max_price_after"), e["price_usd"])
        latest_ret = _ret(latest, e["price_usd"])
        if (latest_ret is not None and latest_ret >= 0.5) or (peak is not None and peak >= 1.0):
            hits += 1
    result["hit_rate"] = round(hits / n, 4)
    delays = [e["delay_seconds"] for e in scored if e.get("delay_seconds") is not None]
    result["median_delay_seconds"] = round(statistics.median(delays)) if delays else None
    return result
