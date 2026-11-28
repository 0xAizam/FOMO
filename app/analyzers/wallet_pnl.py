"""Wallet performance from a stream of buys and sells (pure functions, no I/O).

Accounting is FIFO with lots, so partial sells are exact: a sell consumes the oldest lots first, the
cost of the consumed part (including buy fees) is compared with the net proceeds (sell value minus fee)
of the matched part. Everything is in USD at the time of each trade, as reported by the data provider.

Honesty rules built in:
* a sell with no recorded purchase to match (history starts after the wallet's real first buy) is NOT
  turned into profit: it is counted as ``unmatched`` and the result is flagged ``partial``;
* unrealized PnL needs a current price per open token; tokens without a price are listed, not guessed;
* too few closed positions -> ``insufficient``; no verdict is ever derived from trading volume;
* a window only counts realised events inside it, but cost basis comes from the full stored history.
"""

from __future__ import annotations

import statistics
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

WINDOWS: dict[str, timedelta | None] = {
    "24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30),
    "90d": timedelta(days=90), "all": None,
}
EPS = 1e-12
MIN_CLOSED_TOKENS = 3
MIN_REALIZED_EVENTS = 5
CURVE_POINTS = 200


def _ts(value: Any) -> float:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    return float(value)


def _f(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class Lot:
    qty: float
    unit_cost: float  # USD per token including the buy fee
    t: float
    unit_price: float  # USD per token without fee (for average entry price)


@dataclass
class Realized:
    t: float
    token: str
    symbol: str | None
    qty: float
    cost: float
    proceeds: float
    pnl: float
    hold_seconds: float  # qty-weighted holding time of the matched lots
    sell_price: float | None


@dataclass
class Ledger:
    realized: list[Realized] = field(default_factory=list)
    open_lots: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))
    symbols: dict[str, str | None] = field(default_factory=dict)
    unmatched_sells: int = 0
    unmatched_usd: float = 0.0
    invalid: int = 0
    ignored_transfers: int = 0
    trades: list[dict[str, Any]] = field(default_factory=list)  # normalised buys/sells in time order


def build_ledger(raw_trades: list[dict[str, Any]]) -> Ledger:
    """Replay trades in time order. Each trade: side, token, token_amount, usd_value, fee_usd, price_usd, traded_at."""
    ledger = Ledger()
    ordered = sorted(enumerate(raw_trades), key=lambda p: (_ts(p[1]["traded_at"]), p[0]))
    for _, trade in ordered:
        side = str(trade.get("side") or "").lower()
        if side in {"transfer_in", "transfer_out", "transferin", "transferout"}:
            ledger.ignored_transfers += 1
            continue
        if side not in {"buy", "sell"}:
            ledger.invalid += 1
            continue
        token = str(trade.get("token_address") or trade.get("token") or "")
        qty, usd, price = _f(trade.get("token_amount")), _f(trade.get("usd_value")), _f(trade.get("price_usd"))
        fee = _f(trade.get("fee_usd")) or 0.0
        if (qty is None or qty <= 0) and usd and price:
            qty = usd / price
        if usd is None and qty and price:
            usd = qty * price
        if not token or qty is None or qty <= EPS or usd is None or usd < 0:
            ledger.invalid += 1
            continue
        t = _ts(trade["traded_at"])
        symbol = trade.get("token_symbol")
        if symbol:
            ledger.symbols[token] = symbol
        ledger.symbols.setdefault(token, None)
        record = {"t": t, "side": side, "token": token, "qty": qty, "usd": usd, "fee": fee,
                  "price": price if price else usd / qty}
        ledger.trades.append(record)
        if side == "buy":
            ledger.open_lots[token].append(Lot(qty, (usd + fee) / qty, t, record["price"]))
            continue
        net = usd - fee
        remaining, cost, matched_qty, weighted_hold = qty, 0.0, 0.0, 0.0
        lots = ledger.open_lots[token]
        while remaining > EPS and lots:
            lot = lots[0]
            take = min(lot.qty, remaining)
            cost += take * lot.unit_cost
            matched_qty += take
            weighted_hold += take * (t - lot.t)
            lot.qty -= take
            remaining -= take
            if lot.qty <= EPS:
                lots.popleft()
        if remaining > EPS:
            ledger.unmatched_sells += 1
            ledger.unmatched_usd += usd * remaining / qty
        if matched_qty > EPS:
            proceeds = net * matched_qty / qty
            ledger.realized.append(Realized(
                t=t, token=token, symbol=symbol, qty=matched_qty, cost=cost, proceeds=proceeds,
                pnl=proceeds - cost, hold_seconds=weighted_hold / matched_qty, sell_price=record["price"],
            ))
    return ledger


def _drawdown(events: list[Realized]) -> tuple[float, float | None, list[tuple[float, float]]]:
    """Max peak-to-trough fall of the cumulative realised PnL, and the curve itself."""
    cumulative, peak, worst, worst_peak = 0.0, 0.0, 0.0, 0.0
    curve = []
    for event in sorted(events, key=lambda e: e.t):
        cumulative += event.pnl
        curve.append((event.t, cumulative))
        if cumulative > peak:
            peak = cumulative
        fall = peak - cumulative
        if fall > worst:
            worst, worst_peak = fall, peak
    pct = worst / worst_peak if worst_peak > 0 else None
    return worst, pct, curve


def _downsample(curve: list[tuple[float, float]], limit: int = CURVE_POINTS) -> list[dict[str, float]]:
    if len(curve) > limit:
        step = len(curve) / limit
        curve = [curve[int(i * step)] for i in range(limit)] + [curve[-1]]
    return [{"t": t, "pnl": round(v, 2)} for t, v in curve]


def _window_metrics(ledger: Ledger, now: float, span: timedelta | None) -> dict[str, Any]:
    start = now - span.total_seconds() if span else None
    def inside(t: float) -> bool:
        return start is None or t >= start

    events = [e for e in ledger.realized if inside(e.t)]
    buys = [t for t in ledger.trades if t["side"] == "buy" and inside(t["t"])]
    sells = [t for t in ledger.trades if t["side"] == "sell" and inside(t["t"])]
    profit = sum(e.pnl for e in events if e.pnl > 0)
    loss = -sum(e.pnl for e in events if e.pnl < 0)
    realized = profit - loss
    cost_basis = sum(e.cost for e in events)
    won = sum(1 for e in events if e.pnl > 1e-9)
    lost = sum(1 for e in events if e.pnl < -1e-9)

    by_token: dict[str, float] = defaultdict(float)
    for e in events:
        by_token[e.token] += e.pnl
    token_won = sum(1 for v in by_token.values() if v > 1e-9)
    token_lost = sum(1 for v in by_token.values() if v < -1e-9)

    weight = sum(e.qty for e in events)
    avg_hold = sum(e.hold_seconds * e.qty for e in events) / weight if weight > EPS else None
    median_hold = statistics.median(e.hold_seconds for e in events) if events else None
    dd_usd, dd_pct, curve = _drawdown(events)

    ranked = sorted(by_token.items(), key=lambda kv: kv[1])

    def ref(item):
        token, pnl = item
        return {"token_address": token, "symbol": ledger.symbols.get(token), "realized_pnl_usd": round(pnl, 2)}

    return {
        "realized_pnl_usd": round(realized, 2),
        "gross_profit_usd": round(profit, 2), "gross_loss_usd": round(loss, 2),
        "realized_cost_basis_usd": round(cost_basis, 2),
        "roi": round(realized / cost_basis, 4) if cost_basis > EPS else None,
        "trades_total": len(buys) + len(sells), "buys": len(buys), "sells": len(sells),
        "trades_won": won, "trades_lost": lost,
        "win_rate": round(won / (won + lost), 4) if won + lost else None,
        "loss_rate": round(lost / (won + lost), 4) if won + lost else None,
        "tokens_closed": len(by_token), "tokens_won": token_won, "tokens_lost": token_lost,
        "token_win_rate": round(token_won / (token_won + token_lost), 4) if token_won + token_lost else None,
        "avg_hold_seconds": round(avg_hold) if avg_hold is not None else None,
        "median_hold_seconds": round(median_hold) if median_hold is not None else None,
        "avg_buy_size_usd": round(sum(b["usd"] for b in buys) / len(buys), 2) if buys else None,
        "avg_sell_size_usd": round(sum(s["usd"] for s in sells) / len(sells), 2) if sells else None,
        "fees_paid_usd": round(sum(t["fee"] for t in buys + sells), 4),
        "max_drawdown_usd": round(dd_usd, 2), "max_drawdown_pct_of_peak": round(dd_pct, 4) if dd_pct is not None else None,
        "best_token": ref(ranked[-1]) if ranked else None,
        "worst_token": ref(ranked[0]) if ranked else None,
        "_curve": curve, "_events": len(events),
    }


def analyze_wallet(
    raw_trades: list[dict[str, Any]], now: datetime | float | None = None,
    prices: dict[str, float] | None = None, history_complete: bool = False,
) -> dict[str, Any]:
    """Full performance report for one wallet.

    ``prices`` maps token address -> current USD price (from a provider snapshot) for unrealized PnL.
    ``history_complete`` says the stored trades reach back to the wallet's real first trade.
    """
    now_ts = _ts(now) if now is not None else datetime.now(UTC).timestamp()
    ledger = build_ledger(raw_trades)
    windows: dict[str, dict[str, Any]] = {}
    curve_all: list[tuple[float, float]] = []
    for name, span in WINDOWS.items():
        metrics = _window_metrics(ledger, now_ts, span)
        curve = metrics.pop("_curve")
        if name == "all":
            curve_all = curve
        n_events = metrics.pop("_events")
        windows[name] = {**metrics, "reliability": None, "warnings": []}
        warnings = windows[name]["warnings"]
        if n_events < MIN_REALIZED_EVENTS or metrics["tokens_closed"] < MIN_CLOSED_TOKENS:
            reliability = "insufficient"
            warnings.append(
                f"only {n_events} realised sells on {metrics['tokens_closed']} tokens in this window "
                f"(need {MIN_REALIZED_EVENTS} sells on {MIN_CLOSED_TOKENS} tokens for a verdict)"
            )
        elif ledger.unmatched_sells or ledger.invalid or not history_complete:
            reliability = "partial"
        else:
            reliability = "complete"
        if ledger.unmatched_sells:
            warnings.append(
                f"{ledger.unmatched_sells} sells (${ledger.unmatched_usd:,.0f}) have no recorded purchase and are "
                "excluded from PnL (history starts after the wallet's first buy)"
            )
        if not history_complete:
            warnings.append("stored history may not reach back to the wallet's first trade")
        if ledger.invalid:
            warnings.append(f"{ledger.invalid} unreadable trades were skipped")
        if metrics["buys"] + metrics["sells"] and metrics["fees_paid_usd"] == 0:
            warnings.append("no fee data in these trades: PnL is gross of fees")
        windows[name]["reliability"] = reliability
        realized, roi = metrics["realized_pnl_usd"], metrics["roi"]
        if reliability == "insufficient":
            verdict = "insufficient_data"
        elif realized > 0 and roi is not None and roi > 0:
            verdict = "profitable"
        elif realized < 0:
            verdict = "unprofitable"
        else:
            verdict = "mixed"
        # the verdict never looks at trading volume: only realised PnL on enough closed positions
        windows[name]["assessment"] = verdict

    open_positions, unrealized, unpriced_cost, open_cost = [], 0.0, 0.0, 0.0
    prices = prices or {}
    for token, lots in ledger.open_lots.items():
        qty = sum(lot.qty for lot in lots)
        if qty <= EPS:
            continue
        cost = sum(lot.qty * lot.unit_cost for lot in lots)
        price = prices.get(token)
        value = qty * price if price else None
        open_cost += cost
        if value is None:
            unpriced_cost += cost
        else:
            unrealized += value - cost
        open_positions.append({
            "token_address": token, "symbol": ledger.symbols.get(token), "qty": qty, "cost_usd": round(cost, 2),
            "avg_entry_price": cost / qty, "current_price": price,
            "value_usd": round(value, 2) if value is not None else None,
            "unrealized_pnl_usd": round(value - cost, 2) if value is not None else None,
            "opened_at": min(lot.t for lot in lots),
        })
    open_positions.sort(key=lambda p: -p["cost_usd"])

    token_rows = _token_breakdown(ledger, prices)
    first_t = ledger.trades[0]["t"] if ledger.trades else None
    last_t = ledger.trades[-1]["t"] if ledger.trades else None
    return {
        "windows": windows,
        "unrealized": {
            # None when there are open positions but no price for any of them (never guessed)
            "pnl_usd": round(unrealized, 2) if not open_positions or open_cost - unpriced_cost > EPS else None,
            "complete": unpriced_cost <= EPS,  # False: some open tokens have no current price
            "open_positions": len(open_positions), "open_cost_usd": round(open_cost, 2),
            "unpriced_cost_usd": round(unpriced_cost, 2),
            "scope": "all open positions as of now (not limited to the window)",
        },
        "open_positions": open_positions, "tokens": token_rows,
        "curve": _downsample(curve_all),
        "coverage": {
            "trades_used": len(ledger.trades), "first_trade_at": first_t, "last_trade_at": last_t,
            "history_complete": history_complete, "unmatched_sells": ledger.unmatched_sells,
            "unmatched_usd": round(ledger.unmatched_usd, 2), "invalid_trades": ledger.invalid,
            "ignored_transfers": ledger.ignored_transfers,
        },
    }


def _token_breakdown(ledger: Ledger, prices: dict[str, float]) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for trade in ledger.trades:
        s = stats.setdefault(trade["token"], {
            "buy_usd": 0.0, "buy_qty": 0.0, "sell_usd": 0.0, "sell_qty": 0.0, "buys": 0, "sells": 0,
            "first_buy": None, "last_sell": None,
        })
        if trade["side"] == "buy":
            s["buy_usd"] += trade["usd"]
            s["buy_qty"] += trade["qty"]
            s["buys"] += 1
            s["first_buy"] = trade["t"] if s["first_buy"] is None else min(s["first_buy"], trade["t"])
        else:
            s["sell_usd"] += trade["usd"]
            s["sell_qty"] += trade["qty"]
            s["sells"] += 1
            s["last_sell"] = trade["t"] if s["last_sell"] is None else max(s["last_sell"], trade["t"])
    realized: dict[str, float] = defaultdict(float)
    for e in ledger.realized:
        realized[e.token] += e.pnl
    rows = []
    for token, s in stats.items():
        open_qty = sum(lot.qty for lot in ledger.open_lots.get(token, ()))
        rows.append({
            "token_address": token, "symbol": ledger.symbols.get(token),
            "buys": s["buys"], "sells": s["sells"],
            "bought_usd": round(s["buy_usd"], 2), "sold_usd": round(s["sell_usd"], 2),
            "avg_entry_price": s["buy_usd"] / s["buy_qty"] if s["buy_qty"] > EPS else None,
            "avg_exit_price": s["sell_usd"] / s["sell_qty"] if s["sell_qty"] > EPS else None,
            "realized_pnl_usd": round(realized.get(token, 0.0), 2),
            "first_buy_at": s["first_buy"], "last_sell_at": s["last_sell"],
            "open_qty": open_qty, "status": "open" if open_qty > EPS and not s["sells"] else
            ("partial" if open_qty > EPS else "closed"),
            "current_price": prices.get(token),
        })
    rows.sort(key=lambda r: -abs(r["realized_pnl_usd"]))
    return rows
