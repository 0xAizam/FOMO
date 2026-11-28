"""Wallet behaviour analysis from stored trades (pure functions, no I/O, only data up to ``now``).

* ``classify_style``       - sniper / scalper / swing / holder, every label with its evidence and a confidence;
* ``token_phases``         - per token: accumulating / distributing / neutral (recent USD flow, buys vs sells);
* ``behavior_change``      - last 30 days against the 30 days before (frequency, size, breadth, buy/sell mix);
* ``anomalies``            - bursts, oversized buys and dormancy breaks measured against the wallet's own baseline;
* ``rank_score``           - transparent 0-100 quality score of a wallet from its computed performance.

Too little data always yields ``insufficient_data`` - never an invented label.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any

from app.analyzers.wallet_pnl import build_ledger

MIN_TRADES_STYLE = 10
MIN_TRADES_CHANGE = 10
DAY = 86_400.0


def _stats(trades: list[dict[str, Any]], realized: list[Any]) -> dict[str, Any]:
    buys = [t for t in trades if t["side"] == "buy"]
    span_days = (max(t["t"] for t in trades) - min(t["t"] for t in trades)) / DAY if trades else 0.0
    holds = [e.hold_seconds for e in realized]
    return {
        "trades": len(trades), "buys": len(buys), "sells": len(trades) - len(buys),
        "span_days": round(span_days, 2),
        "trades_per_active_day": round(len(trades) / max(len({int(t["t"] // DAY) for t in trades}), 1), 2) if trades else 0.0,
        "median_hold_seconds": statistics.median(holds) if holds else None,
        "tokens": len({t["token"] for t in trades}),
        "median_buy_usd": statistics.median([t["usd"] for t in buys]) if buys else None,
    }


def classify_style(raw_trades: list[dict[str, Any]], early_share: float | None = None) -> dict[str, Any]:
    """``early_share`` = fraction of the wallet's scored entries that were early entries (None if unknown)."""
    ledger = build_ledger(raw_trades)
    stats = _stats(ledger.trades, ledger.realized)
    if stats["trades"] < MIN_TRADES_STYLE or stats["median_hold_seconds"] is None:
        return {"style": "insufficient_data", "confidence": "none", "stats": stats,
                "evidence": [f"needs {MIN_TRADES_STYLE}+ trades and at least one closed position"]}
    hold_h = stats["median_hold_seconds"] / 3600
    per_day = stats["trades_per_active_day"]
    evidence = [f"median hold {hold_h:.1f} h", f"{per_day:.1f} trades per active day", f"{stats['tokens']} tokens"]
    if early_share is not None:
        evidence.append(f"{early_share:.0%} of scored entries were early entries")
    if early_share is not None and early_share >= 0.5 and hold_h < 24:
        style = "sniper"
    elif hold_h < 1 and per_day >= 4:
        style = "scalper"
    elif hold_h < 24 * 7:
        style = "swing"
    else:
        style = "holder"
    confidence = "high" if stats["trades"] >= 60 else "medium" if stats["trades"] >= 25 else "low"
    return {"style": style, "confidence": confidence, "stats": stats, "evidence": evidence}


def token_phases(raw_trades: list[dict[str, Any]], now: datetime, recent_days: int = 7) -> list[dict[str, Any]]:
    ledger = build_ledger(raw_trades)
    cutoff = now.timestamp() - recent_days * DAY
    per: dict[str, dict[str, float]] = defaultdict(lambda: {"buy_usd": 0.0, "sell_usd": 0.0, "buys": 0, "sells": 0})
    for t in ledger.trades:
        if t["t"] < cutoff or t["t"] > now.timestamp():
            continue
        p = per[t["token"]]
        p["buy_usd" if t["side"] == "buy" else "sell_usd"] += t["usd"]
        p["buys" if t["side"] == "buy" else "sells"] += 1
    out = []
    for token, p in per.items():
        net = p["buy_usd"] - p["sell_usd"]
        if p["buys"] >= 2 and p["buy_usd"] >= 2 * p["sell_usd"] and net > 0:
            phase = "accumulating"
        elif p["sells"] >= 2 and p["sell_usd"] >= 2 * p["buy_usd"] and net < 0:
            phase = "distributing"
        else:
            phase = "neutral"
        out.append({"token_address": token, "symbol": ledger.symbols.get(token), "phase": phase, "net_usd": round(net, 2),
                    "buy_usd": round(p["buy_usd"], 2), "sell_usd": round(p["sell_usd"], 2), "buys": p["buys"], "sells": p["sells"],
                    "window_days": recent_days})
    out.sort(key=lambda r: -abs(r["net_usd"]))
    return out


def _period(trades: list[dict[str, Any]], start: float, end: float) -> dict[str, Any]:
    rows = [t for t in trades if start <= t["t"] < end]
    buys = [t for t in rows if t["side"] == "buy"]
    days = (end - start) / DAY
    return {
        "trades_per_day": round(len(rows) / days, 3), "trades": len(rows), "tokens": len({t["token"] for t in rows}),
        "avg_buy_usd": round(sum(t["usd"] for t in buys) / len(buys), 2) if buys else None,
        "buy_share": round(len(buys) / len(rows), 3) if rows else None,
    }


def behavior_change(raw_trades: list[dict[str, Any]], now: datetime, days: int = 30) -> dict[str, Any]:
    trades = build_ledger(raw_trades).trades
    end = now.timestamp()
    recent = _period(trades, end - days * DAY, end)
    before = _period(trades, end - 2 * days * DAY, end - days * DAY)
    if recent["trades"] < MIN_TRADES_CHANGE and before["trades"] < MIN_TRADES_CHANGE:
        return {"status": "insufficient_data", "days": days, "recent": recent, "before": before, "changes": [],
                "note": f"needs {MIN_TRADES_CHANGE}+ trades in at least one of the two periods"}
    changes = []

    def rel(name: str, a: float | None, b: float | None, label: str) -> None:
        if a is None or b is None or b == 0:
            return
        ratio = a / b
        if ratio >= 2 or ratio <= 0.5:
            changes.append({"metric": name, "before": b, "recent": a, "ratio": round(ratio, 2),
                            "direction": "up" if ratio > 1 else "down", "text": f"{label} {'rose' if ratio > 1 else 'fell'} {abs(ratio - 1):.0%}"})

    rel("trades_per_day", recent["trades_per_day"], before["trades_per_day"], "trading frequency")
    rel("avg_buy_usd", recent["avg_buy_usd"], before["avg_buy_usd"], "average buy size")
    rel("tokens", float(recent["tokens"]), float(before["tokens"]) or None, "number of tokens traded")
    if recent["buy_share"] is not None and before["buy_share"] is not None and abs(recent["buy_share"] - before["buy_share"]) >= 0.25:
        changes.append({"metric": "buy_share", "before": before["buy_share"], "recent": recent["buy_share"],
                        "direction": "up" if recent["buy_share"] > before["buy_share"] else "down",
                        "text": f"share of buys moved from {before['buy_share']:.0%} to {recent['buy_share']:.0%}"})
    return {"status": "changed" if changes else "stable", "days": days, "recent": recent, "before": before, "changes": changes}


def anomalies(raw_trades: list[dict[str, Any]], now: datetime, baseline_days: int = 30, recent_days: int = 3) -> dict[str, Any]:
    trades = build_ledger(raw_trades).trades
    end = now.timestamp()
    base_start, recent_start = end - (baseline_days + recent_days) * DAY, end - recent_days * DAY
    base = [t for t in trades if base_start <= t["t"] < recent_start]
    recent = [t for t in trades if recent_start <= t["t"] <= end]
    if len(base) < MIN_TRADES_CHANGE:
        return {"status": "insufficient_data", "items": [], "note": f"needs {MIN_TRADES_CHANGE}+ trades in the {baseline_days} days before the last {recent_days}"}
    items = []
    daily = [0] * baseline_days
    for t in base:
        daily[min(int((t["t"] - base_start) // DAY), baseline_days - 1)] += 1
    mean, sd = statistics.fmean(daily), statistics.pstdev(daily)
    per_day_recent = len(recent) / recent_days
    if per_day_recent >= mean + 3 * max(sd, 1.0) and len(recent) >= 5:
        items.append({"type": "activity_burst", "severity": "potential",
                      "evidence": f"{per_day_recent:.1f} trades/day recently vs {mean:.1f} ± {sd:.1f} baseline"})
    buy_sizes = [t["usd"] for t in base if t["side"] == "buy"]
    if buy_sizes:
        median = statistics.median(buy_sizes)
        for t in recent:
            if t["side"] == "buy" and t["usd"] >= max(5 * median, 1000):
                items.append({"type": "oversized_buy", "severity": "potential", "token": t["token"], "usd": round(t["usd"], 2),
                              "evidence": f"${t['usd']:,.0f} buy vs ${median:,.0f} median"})
    last_base = max(t["t"] for t in base)
    quiet_before = (min((t["t"] for t in recent), default=end) - last_base) / DAY
    if recent and quiet_before >= 14 and len(recent) >= 5:
        items.append({"type": "dormancy_break", "severity": "potential", "evidence": f"{len(recent)} trades after {quiet_before:.0f} quiet days"})
    return {"status": "anomalies" if items else "none", "items": items[:20], "baseline_days": baseline_days, "recent_days": recent_days}


def rank_score(metrics: dict[str, Any], early_score: float | None = None) -> dict[str, Any] | None:
    """0-100 from a computed performance window. ``None`` when the numbers cannot support a ranking."""
    if metrics.get("reliability") == "insufficient" or metrics.get("assessment") == "insufficient_data":
        return None
    closed = metrics.get("tokens_closed") or 0
    roi, token_win = metrics.get("roi"), metrics.get("token_win_rate")
    if roi is None or token_win is None or closed < 3:
        return None
    shrunk_win = (token_win * closed + 0.5 * 10) / (closed + 10)          # small samples are pulled toward 50 %
    roi_part = max(0.0, min(1.0, (roi + 0.5) / 2.5))                         # -50 % .. +200 %
    gross_loss = metrics.get("gross_loss_usd") or 0
    pf = (metrics.get("gross_profit_usd") or 0) / gross_loss if gross_loss > 0 else 3.0
    pf_part = max(0.0, min(1.0, pf / 3))
    parts = {"token_win_rate": round(35 * shrunk_win / 1.0, 2), "roi": round(35 * roi_part, 2), "profit_factor": round(20 * pf_part, 2),
             "early_entry": round(10 * (early_score / 100), 2) if early_score is not None else 5.0}
    score = sum(parts.values()) * (0.9 if metrics.get("reliability") == "partial" else 1.0)
    return {"score": round(score, 1), "components": parts, "closed_tokens": closed,
            "reliability": metrics.get("reliability"), "early_score_used": early_score is not None}
