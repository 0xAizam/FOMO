"""How well does a wallet time its trades? (pure functions, no I/O, only data up to ``now``)

* ``positions_from_trades`` - closed positions (first buy ... position back to zero) with cost, proceeds, PnL, average entry / exit price;
* ``evaluate_position``     - did the price pump AFTER the entry (``pre_pump``), did it dump AFTER the exit (``pre_dump_exit``) and how
                              much of the top did the wallet capture (``capture_ratio``)?  Uses only prices observed after the event and
                              only windows that have matured; missing data is ``None`` (unknown), never ``False``;
* ``build_profile``         - rates with their sample sizes, shrunk toward the population baseline, a transparent 0-100 score and a
                              ``qualifies`` flag that needs enough evidence.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any

from app.analyzers.wallet_pnl import build_ledger

PUMP_FACTOR = 1.5          # price at least 1.5x the entry price within the window = a pump followed the entry
DUMP_FACTOR = 0.7          # price at most 0.7x the exit price within the window = a dump followed the exit
WINDOW_SECONDS = 24 * 3600
MIN_POINTS = 3             # observed prices needed before a "no pump" / "no dump" verdict is trusted
MIN_POSITIONS = 8
MIN_PUMP_KNOWN = 5
MIN_DUMP_KNOWN = 3
SHRINK = 5.0               # pseudo-observations pulling a small sample toward the baseline
DEFAULT_BASELINE = {"pump_rate": 0.30, "dump_rate": 0.30}
EPS = 1e-9


def positions_from_trades(raw_trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """(closed positions, number of still open positions). Sells with no recorded purchase are ignored, never turned into profit."""
    ledger = build_ledger(raw_trades)
    per_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in ledger.trades:
        per_token[t["token"]].append(t)
    closed: list[dict[str, Any]] = []
    open_count = 0
    for token, trades in per_token.items():
        cur: dict[str, Any] | None = None
        for t in sorted(trades, key=lambda x: x["t"]):
            if t["side"] == "buy":
                if cur is None:
                    cur = {"token": token, "symbol": ledger.symbols.get(token), "opened_ts": t["t"], "cost": 0.0, "proceeds": 0.0, "qty_in": 0.0,
                           "held": 0.0, "buy_value": 0.0, "sold_qty": 0.0, "sell_value": 0.0}
                cur["cost"] += t["usd"] + t["fee"]
                cur["qty_in"] += t["qty"]
                cur["held"] += t["qty"]
                cur["buy_value"] += t["price"] * t["qty"]
            elif cur is not None:
                sold = min(t["qty"], cur["held"])
                share = sold / t["qty"] if t["qty"] > 0 else 0.0
                cur["proceeds"] += (t["usd"] - t["fee"]) * share
                cur["sold_qty"] += sold
                cur["sell_value"] += t["price"] * sold
                cur["held"] -= sold
                if cur["held"] <= max(cur["qty_in"] * 1e-6, EPS):
                    closed.append({
                        "token": token, "symbol": cur["symbol"], "opened_ts": cur["opened_ts"], "closed_ts": t["t"], "cost": cur["cost"],
                        "proceeds": cur["proceeds"], "pnl": cur["proceeds"] - cur["cost"],
                        "roi": (cur["proceeds"] - cur["cost"]) / cur["cost"] if cur["cost"] > EPS else None,
                        "hold_seconds": int(t["t"] - cur["opened_ts"]),
                        "entry_price": cur["buy_value"] / cur["qty_in"] if cur["qty_in"] > EPS else None,
                        "exit_price": cur["sell_value"] / cur["sold_qty"] if cur["sold_qty"] > EPS else None,
                    })
                    cur = None
        if cur is not None and cur["held"] > EPS:
            open_count += 1
    closed.sort(key=lambda p: p["closed_ts"])
    return closed, open_count


def evaluate_position(
    position: dict[str, Any], series: list[tuple[float, float]], now: float,
    peak_after_entry: float | None = None, min_after_exit: float | None = None, source: str = "observed_trades",
) -> dict[str, Any]:
    """Outcome flags of one position. ``series`` = (timestamp, price) observations of the token. Candle-derived extremes may be passed in
    (``peak_after_entry`` over 24h after the entry, ``min_after_exit`` over 24h after the exit); they take precedence over the series."""
    entry, exit_, opened, closed = position.get("entry_price"), position.get("exit_price"), position["opened_ts"], position["closed_ts"]
    out: dict[str, Any] = {"pre_pump": None, "pre_dump_exit": None, "capture_ratio": None, "peak_after_entry": None, "min_after_exit": None,
                           "price_points": 0, "outcome_source": None}
    usable = sorted((ts, p) for ts, p in series if p and p > 0 and ts <= now)
    entry_end, exit_end = min(opened + WINDOW_SECONDS, now), min(closed + WINDOW_SECONDS, now)

    pts_entry = [p for ts, p in usable if opened <= ts <= entry_end]
    peak = peak_after_entry if peak_after_entry else (max(pts_entry) if len(pts_entry) >= 1 else None)
    out["price_points"] = len(pts_entry)
    if entry and peak:
        out["peak_after_entry"] = peak
        if peak >= entry * PUMP_FACTOR:
            out["pre_pump"] = True                                  # a pump that already happened cannot un-happen
            out["outcome_source"] = source if peak_after_entry else "observed_trades"
        elif opened + WINDOW_SECONDS <= now and (peak_after_entry or len(pts_entry) >= MIN_POINTS):
            out["pre_pump"] = False                                 # the whole window is known and no pump came
            out["outcome_source"] = source if peak_after_entry else "observed_trades"

    pts_exit = [p for ts, p in usable if closed < ts <= exit_end]
    low = min_after_exit if min_after_exit else (min(pts_exit) if pts_exit else None)
    if exit_ and low:
        out["min_after_exit"] = low
        if low <= exit_ * DUMP_FACTOR:
            out["pre_dump_exit"] = True
            out["outcome_source"] = out["outcome_source"] or (source if min_after_exit else "observed_trades")
        elif closed + WINDOW_SECONDS <= now and (min_after_exit or len(pts_exit) >= MIN_POINTS):
            out["pre_dump_exit"] = False
            out["outcome_source"] = out["outcome_source"] or (source if min_after_exit else "observed_trades")

    pts_all = [p for ts, p in usable if opened <= ts <= exit_end]
    top = max(pts_all + ([peak_after_entry] if peak_after_entry else [])) if pts_all or peak_after_entry else None
    if exit_ and top and (len(pts_all) >= MIN_POINTS or peak_after_entry):
        out["capture_ratio"] = round(min(exit_ / top, 1.0), 4)
    return out


def _wilson_low(hits: int, n: int, z: float = 1.64) -> float | None:
    if n == 0:
        return None
    p = hits / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return round((centre - margin) / denom, 4)


def _shrunk(hits: int, known: int, baseline: float) -> float:
    return (hits + baseline * SHRINK) / (known + SHRINK)


def build_profile(positions: list[dict[str, Any]], baseline: dict[str, float] | None = None, now: float | None = None) -> dict[str, Any]:
    """``positions`` = closed positions merged with their evaluation (keys of both functions above)."""
    base = {**DEFAULT_BASELINE, **(baseline or {})}
    rows = [p for p in positions if now is None or p["closed_ts"] <= now]
    n = len(rows)
    pump_known = [p for p in rows if p.get("pre_pump") is not None]
    dump_known = [p for p in rows if p.get("pre_dump_exit") is not None]
    pump_hits = sum(1 for p in pump_known if p["pre_pump"])
    dump_hits = sum(1 for p in dump_known if p["pre_dump_exit"])
    wins = sum(1 for p in rows if p["pnl"] > 0)
    captures = [p["capture_ratio"] for p in rows if p.get("capture_ratio") is not None]
    rois = [p["roi"] for p in rows if p.get("roi") is not None]
    net = sum(p["pnl"] for p in rows)
    pump_s, dump_s = _shrunk(pump_hits, len(pump_known), base["pump_rate"]), _shrunk(dump_hits, len(dump_known), base["dump_rate"])
    win_s = _shrunk(wins, n, 0.5)
    capture = statistics.fmean(captures) if captures else None
    capture_s = (sum(captures) + 0.5 * SHRINK) / (len(captures) + SHRINK)
    median_roi = statistics.median(rois) if rois else None
    roi_part = max(0.0, min(1.0, ((median_roi if median_roi is not None else 0.0) + 0.5) / 2.5))
    parts = {"pump_entries": round(30 * pump_s, 2), "dump_exits": round(25 * dump_s, 2), "win_rate": round(20 * win_s, 2),
             "capture": round(15 * capture_s, 2), "roi": round(10 * roi_part, 2)}
    score = round(sum(parts.values()), 1) if n else None
    warnings = []
    if n < MIN_POSITIONS:
        warnings.append(f"only {n} closed positions (needs {MIN_POSITIONS})")
    if len(pump_known) < MIN_PUMP_KNOWN:
        warnings.append(f"entry outcome known for only {len(pump_known)} positions (needs {MIN_PUMP_KNOWN})")
    if len(dump_known) < MIN_DUMP_KNOWN:
        warnings.append(f"exit outcome known for only {len(dump_known)} positions (needs {MIN_DUMP_KNOWN})")
    qualifies = bool(n >= MIN_POSITIONS and len(pump_known) >= MIN_PUMP_KNOWN and len(dump_known) >= MIN_DUMP_KNOWN
                     and net > 0 and score is not None and score >= 55)
    return {
        "score": score, "qualifies": qualifies, "positions": n, "components": parts, "warnings": warnings,
        "metrics": {
            "closed_positions": n, "wins": wins, "win_rate": round(wins / n, 4) if n else None, "net_pnl_usd": round(net, 2),
            "median_roi": None if median_roi is None else round(median_roi, 4),
            "median_hold_seconds": int(statistics.median(p["hold_seconds"] for p in rows)) if rows else None,
            "entries_judged": len(pump_known), "pre_pump_entries": pump_hits, "pre_pump_rate": round(pump_hits / len(pump_known), 4) if pump_known else None,
            "pre_pump_rate_lower_bound": _wilson_low(pump_hits, len(pump_known)),
            "exits_judged": len(dump_known), "pre_dump_exits": dump_hits, "pre_dump_rate": round(dump_hits / len(dump_known), 4) if dump_known else None,
            "pre_dump_rate_lower_bound": _wilson_low(dump_hits, len(dump_known)),
            "avg_capture_ratio": None if capture is None else round(capture, 4),
            "baseline": base, "first_closed_ts": rows[0]["closed_ts"] if rows else None, "last_closed_ts": rows[-1]["closed_ts"] if rows else None,
        },
    }


def population_baseline(profiles: list[dict[str, Any]]) -> dict[str, float]:
    """Pooled pump / dump rates over many wallets (the 'average wallet'), used as the shrinkage target."""
    ph = sum(p["metrics"]["pre_pump_entries"] for p in profiles)
    pk = sum(p["metrics"]["entries_judged"] for p in profiles)
    dh = sum(p["metrics"]["pre_dump_exits"] for p in profiles)
    dk = sum(p["metrics"]["exits_judged"] for p in profiles)
    return {"pump_rate": round(ph / pk, 4) if pk >= 30 else DEFAULT_BASELINE["pump_rate"],
            "dump_rate": round(dh / dk, 4) if dk >= 30 else DEFAULT_BASELINE["dump_rate"]}


def as_dt(ts: float, tz) -> datetime:
    return datetime.fromtimestamp(ts, tz)
