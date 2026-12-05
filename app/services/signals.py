"""Signal intelligence: store consensus signals, evaluate them with real candles, backtest and report accuracy.

* ``scan`` (worker) turns strong smart-money consensus into a stored ``Signal`` (once per token per cooldown, never for
  tokens the safety gate blocked, entry price only from a fresh stored trade price).
* ``evaluate_pending`` fills the 1h / 6h / 24h prices from GMGN candles as horizons mature (no look-ahead, same rules
  as early entries).
* ``accuracy`` summarises the stored live signals; ``run_backtest`` replays the stored history (see
  ``app/analyzers/backtest.py`` for the exact bias controls).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.backtest import evaluate_points, replay, summarize
from app.analyzers.consensus import LEVELS, wallet_weight
from app.analyzers.early_entry import SIGNAL_HORIZONS, evaluate_outcome
from app.config.settings import Settings
from app.database.models import Signal, SmartMoneyTrade, WalletPerformance, WalletTrade
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import intelligence as intel
from app.services.charts import normalize_candles
from app.services.early_entries import GIVE_UP_AFTER
from app.services.safety import cache_key
from app.services.smart_money import SECURITY_KEY, load_snapshot, stock_predicate, trade_to_dict
from app.services.wallet_intel import _aware, _dec

LOGGER = logging.getLogger(__name__)
MAX_ENTRY_PRICE_AGE = timedelta(minutes=60)
CLOSE_AFTER = timedelta(days=8)  # a signal still partial after the 7d horizon + slack is closed; unreachable horizons stay empty
HOT_KEY = "hot_tokens"
MAX_INSPECTIONS_PER_SCAN = 4        # live GMGN lookups per scan (each is 3 slow CLI calls on a 1-CPU server); the rest wait for the next scan
RISKY_RECHECK = timedelta(minutes=30)
_RISKY_UNTIL: dict[tuple[str, str], datetime] = {}   # tokens the risk engine rated critical: no signal is stored for them, so without this they were re-inspected every minute


def _signal_plan(first: datetime, now: datetime) -> tuple[str, int, int]:
    """(resolution, seconds, window end) for the candles needed up to the 7-day horizon."""
    horizon = min(now.timestamp(), first.timestamp() + SIGNAL_HORIZONS["7d"])
    span = horizon - first.timestamp()
    name, seconds = ("5m", 300) if span <= 6 * 3600 else ("15m", 900) if span <= 3 * 86400 else ("1h", 3600)
    return name, seconds, int(horizon)


def apply_signal_outcome(s: Signal, outcome: dict[str, Any], now: datetime) -> None:
    for name in SIGNAL_HORIZONS:
        value = outcome.get(f"price_{name}")
        if value is not None:
            setattr(s, f"price_{name}", _dec(value))
    for key in ("max_price_after", "min_price_after"):
        if outcome.get(key) is not None:
            setattr(s, key, _dec(outcome[key]))
    if outcome.get("evaluated_through"):
        s.evaluated_through = datetime.fromtimestamp(outcome["evaluated_through"], UTC)
    if outcome["status"] != "pending":
        s.status = outcome["status"]
    if s.status == "partial" and now - _aware(s.detected_at) > CLOSE_AFTER:
        s.status = "complete"
    s.updated_at = now


def _float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


async def _hot_row(session: AsyncSession, chain: str, token: str) -> dict[str, Any] | None:
    rows, at = await load_snapshot(session, HOT_KEY)
    for row in rows or []:
        if row.get("chain") == chain and str(row.get("address", "")).lower() == token.lower():
            return {**row, "_snapshot_at": at}
    return None


# ------------------------------------------------------------------ live signals

async def scan(session: AsyncSession, settings: Settings, now: datetime | None = None,
               client: GmgnClient | None = None) -> dict[str, int]:
    """Create signals for tokens whose current consensus reaches the configured level.

    With a GMGN ``client`` each NEW signal also stores the liquidity, market cap and risk score read at that moment
    (a few requests per signal, cached); a token the risk engine rates critical gets no signal."""
    if not settings.signals_enabled:
        return {"candidates": 0, "created": 0}
    now = now or datetime.now(UTC)
    since = now - timedelta(hours=24)
    # Only a token that 24h of buys by at least ``signal_min_independent`` different wallets can ever reach the signal level: the others
    # (most of the ~2000 tokens bought in a day) skip the expensive consensus calculation, which used to keep the worker busy for 20+ minutes.
    tokens = (await session.execute(
        select(SmartMoneyTrade.chain, SmartMoneyTrade.token_address).where(
            SmartMoneyTrade.traded_at >= since, SmartMoneyTrade.side == "buy")
        .group_by(SmartMoneyTrade.chain, SmartMoneyTrade.token_address)
        .having(func.count(func.distinct(SmartMoneyTrade.wallet)) >= settings.signal_min_independent))).all()
    blocked, _ = await load_snapshot(session, SECURITY_KEY)
    blocked = blocked or {}
    hidden = await stock_predicate(session, settings)
    floor = LEVELS.index(settings.signal_min_level)
    created = skipped_risky = 0
    weight_cache: dict[tuple[str, str], float | None] = {}   # a wallet's weight is the same for every token of this scan
    inspected = 0
    for chain, token in tokens:
        if _RISKY_UNTIL.get((chain, token), now) > now:
            continue
        if (blocked.get(cache_key(chain, token)) or {}).get("status") == "blocked":
            continue
        last = await session.scalar(select(func.max(Signal.detected_at)).where(
            Signal.chain == chain, Signal.token_address == token))
        if last and now - _aware(last) < timedelta(hours=settings.signal_cooldown_hours):
            continue
        data = await intel.token_consensus(session, chain, token, 24, now, weight_cache=weight_cache)
        c = data["consensus"]
        if hidden(chain, data.get("symbol"), token):
            continue
        if not c or LEVELS.index(c["level"]) < floor or c["independent_buyers"] < settings.signal_min_independent:
            continue
        _, trades = await intel.token_trades(session, chain, token)
        priced = [t for t in trades if t.get("price_usd") and t["traded_at"] <= now]
        latest = max(priced, key=lambda t: t["traded_at"], default=None)
        entry = latest if latest and now - latest["traded_at"] <= MAX_ENTRY_PRICE_AGE else None
        entry_source = "last stored smart-money trade price" if entry else None
        liquidity = mcap = risk_score = None
        sources = ["stored smart-money trades"]
        risk_note = None
        if client is not None:
            if inspected >= MAX_INSPECTIONS_PER_SCAN:
                break   # the remaining candidates are handled by the next scan; a long scan used to freeze the whole worker cycle
            inspected += 1
            try:
                from app.services.inspector import inspect_token

                report = await inspect_token(client, settings, token, chain)
                engine = await intel.token_risk_engine(session, report, now)
                liquidity, mcap, risk_score = report.get("liquidity_usd"), report.get("market_cap_usd"), engine["overall"]
                live = _float(report.get("price_usd"))
                if live and live > 0:   # the price right now beats a trade up to an hour old
                    entry, entry_source = {"price_usd": live, "traded_at": now}, "live GMGN price at detection"
                sources += ["gmgn token info", "gmgn token security", "gmgn token holders"]
                if engine["level"] == "critical":
                    skipped_risky += 1
                    _RISKY_UNTIL[(chain, token)] = now + RISKY_RECHECK
                    continue
            except Exception as exc:  # the signal is still valid without the live context; say so
                risk_note = f"live context unavailable ({type(exc).__name__})"
        if entry is None:   # GMGN unavailable and no recent trade: DexScreener / GeckoTerminal price right now
            from app.services.alert_service import AlertService

            live = _float((await AlertService._live_market(chain, token)).get("price_usd"))
            if live and live > 0:
                entry, entry_source = {"price_usd": live, "traded_at": now}, "public market price at detection (DexScreener / GeckoTerminal)"
                sources.append("public market price")
        if liquidity is None:
            hot = await _hot_row(session, chain, token)
            if hot:
                liquidity, mcap = hot.get("liquidity_usd"), hot.get("market_cap_usd")
                sources.append("hot-token snapshot")
        session.add(Signal(
            signal_key=f"consensus:{chain}:{token}:{int(now.timestamp())}", kind="consensus", chain=chain,
            token_address=token, token_symbol=data.get("symbol"), detected_at=now, level=c["level"],
            score=_dec(c["score"]), independent_buyers=c["independent_buyers"],
            entry_price=_dec(entry["price_usd"]) if entry else None, entry_price_at=entry["traded_at"] if entry else None,
            status="pending" if entry else "nodata",
            liquidity_usd=_dec(liquidity) if liquidity is not None else None,
            market_cap_usd=_dec(mcap) if mcap is not None else None,
            risk_score=_dec(risk_score) if risk_score is not None else None,
            wallets=c.get("buyer_list", [])[:50], data_sources=sources,
            payload={"risk_note": risk_note, "reasons": c["reasons"], "caveats": c["caveats"], "buy_usd": c["buy_usd"], "sell_usd": c["sell_usd"],
                     "weighted_votes": c["weighted_votes"], "unrated_wallets": len(c["unrated_wallets"]),
                     "window_hours": 24, "entry_price_source": entry_source},
        ))
        created += 1
        # commit at once: the loop goes on for minutes over thousands of tokens, and an uncommitted insert would hold
        # SQLite's write lock all that time ("database is locked" in the picks loop and the chain catalog)
        await session.commit()
    await session.commit()
    return {"candidates": len(tokens), "created": created, "skipped_risky": skipped_risky, "inspected": inspected}


async def evaluate_pending(session: AsyncSession, client: GmgnClient, settings: Settings, budget: int,
                           now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(Signal).where(Signal.status.in_(("pending", "partial")))
                                  .order_by(Signal.detected_at))).all()
    todo: dict[tuple[str, str], list[Signal]] = defaultdict(list)
    for s in rows:
        if now - _aware(s.detected_at) > GIVE_UP_AFTER and s.status == "pending":
            s.status = "nodata"
            continue
        if _aware(s.detected_at) + timedelta(minutes=10) > now or not s.entry_price:
            continue
        if s.evaluated_through and _aware(s.evaluated_through) >= _aware(s.detected_at) + timedelta(seconds=SIGNAL_HORIZONS["7d"]):
            s.status = "complete"  # every horizon that can be measured already was: stop re-reading it
            continue
        todo[(s.chain, s.token_address)].append(s)
    requests = updated = 0
    epoch = datetime.fromtimestamp(0, UTC)

    def staleness(item: tuple[tuple[str, str], list[Signal]]) -> datetime:
        # the token whose last attempt is oldest goes first (never tried = its creation time). Oldest-signal-first let two old
        # partial signals take the whole budget every pass, so newer signals were never checked and expired as "nodata".
        return min((_aware(s.updated_at) if s.updated_at else epoch) for s in item[1])

    for (chain, token), signals in sorted(todo.items(), key=staleness):
        if requests >= budget:
            break
        if chain not in settings.gmgn_chain_list:
            continue
        first = min(_aware(s.detected_at) for s in signals)
        name, seconds, until = _signal_plan(first, now)
        requests += 1
        try:
            candles = normalize_candles(await client.market_kline(chain, token, name, since=int(first.timestamp()), until=until))
        except GmgnProviderError as exc:
            if "rate limit" in str(exc).lower() or "queue is full" in str(exc).lower():
                break
            for s in signals:
                s.updated_at = now  # tried: move it behind the others
            continue
        for s in signals:
            outcome = evaluate_outcome(_aware(s.detected_at).timestamp(), float(s.entry_price), candles, now.timestamp(), seconds,
                                       horizons=SIGNAL_HORIZONS, peak_window=86_400)
            apply_signal_outcome(s, outcome, now)
            updated += 1
    await session.commit()
    return {"requests": requests, "updated": updated}


def signal_dict(s: Signal, cost_pct: float = 3.0) -> dict[str, Any]:
    entry = float(s.entry_price) if s.entry_price else None

    def ret(value):
        return round(float(value) / entry - 1 - cost_pct / 100, 4) if value is not None and entry else None

    return {
        "id": s.id, "kind": s.kind, "chain": s.chain, "token_address": s.token_address, "token_symbol": s.token_symbol,
        "detected_at": _aware(s.detected_at), "level": s.level, "score": float(s.score),
        "independent_buyers": s.independent_buyers, "status": s.status, "entry_price": entry,
        "entry_price_at": _aware(s.entry_price_at) if s.entry_price_at else None,
        "price_15m": float(s.price_15m) if s.price_15m is not None else None,
        "price_1h": float(s.price_1h) if s.price_1h is not None else None,
        "price_6h": float(s.price_6h) if s.price_6h is not None else None,
        "price_24h": float(s.price_24h) if s.price_24h is not None else None,
        "price_7d": float(s.price_7d) if s.price_7d is not None else None,
        "return_15m": ret(s.price_15m), "return_1h": ret(s.price_1h), "return_6h": ret(s.price_6h),
        "return_24h": ret(s.price_24h), "return_7d": ret(s.price_7d),
        "liquidity_usd": float(s.liquidity_usd) if s.liquidity_usd is not None else None,
        "market_cap_usd": float(s.market_cap_usd) if s.market_cap_usd is not None else None,
        "risk_score": float(s.risk_score) if s.risk_score is not None else None,
        "wallets": s.wallets or [], "data_sources": s.data_sources or [], "signal_type": s.kind,
        "max_gain": round(float(s.max_price_after) / entry - 1, 4) if s.max_price_after is not None and entry else None,
        "max_drawdown": round(float(s.min_price_after) / entry - 1, 4) if s.min_price_after is not None and entry else None,
        "evaluated_through": _aware(s.evaluated_through) if s.evaluated_through else None,
        "reasons": (s.payload or {}).get("reasons", []), "caveats": (s.payload or {}).get("caveats", []),
        "net_of_cost_pct": cost_pct,
    }


async def accuracy(session: AsyncSession, since: datetime | None = None, cost_pct: float = 3.0) -> dict[str, Any]:
    query = select(Signal)
    if since:
        query = query.where(Signal.detected_at >= since)
    rows = [signal_dict(s, cost_pct) for s in (await session.scalars(query)).all()]
    from app.analyzers.backtest import summarize as _summ

    rows_for_stats = [{**r, **{f"ret_{h}": r[f"return_{h}"] for h in ("15m", "1h", "6h", "24h", "7d")}} for r in rows]
    stats = _summ(rows_for_stats, [])
    stats.pop("baseline", None)
    stats.pop("lift_vs_baseline", None)
    return {"total": len(rows), "by_status": {k: sum(1 for r in rows if r["status"] == k) for k in ("pending", "partial", "complete", "nodata")},
            "cost_pct": cost_pct, **stats,
            "notes": ["Only signals stored by this app are counted; returns are net of the stated round-trip cost.",
                      "nodata signals (no entry price or no candles) are listed in nodata/win_rate_floor, never hidden."]}


# ------------------------------------------------------------------ backtest

async def _weights_fn(session: AsyncSession, wallets: set[str]):
    """weight(wallet, t) using only performance rows computed at or before t."""
    rows = (await session.scalars(select(WalletPerformance).where(
        WalletPerformance.window == "all", WalletPerformance.wallet.in_(list(wallets)) if wallets else False
    ).order_by(WalletPerformance.computed_at))).all()
    history: dict[str, list[tuple[datetime, float | None]]] = defaultdict(list)
    for r in rows:
        history[r.wallet].append((_aware(r.computed_at), wallet_weight((r.metrics or {}).get("assessment"), r.reliability, None)))

    def weight(wallet: str, at: datetime) -> float | None:
        known = None
        for computed, value in history.get(wallet, ()):
            if computed > at:
                break
            known = value
        return known

    return weight


async def run_backtest(
    session: AsyncSession, now: datetime | None = None, days: int = 14, chain: str | None = None,
    window_hours: float = 24, min_level: str = "moderate", min_independent: int = 3, cooldown_hours: float = 6,
    entry_delay_minutes: float = 5, cost_pct: float = 3.0, max_tokens: int = 400,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    start = now - timedelta(days=days)
    q = select(SmartMoneyTrade).where(SmartMoneyTrade.traded_at >= start - timedelta(hours=window_hours))
    if chain:
        q = q.where(SmartMoneyTrade.chain == chain)
    trades = [trade_to_dict(r) for r in (await session.scalars(q)).all()]
    by_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        by_token[f"{t['chain']}:{t['token_address']}"].append(t)
    total_tokens = len(by_token)
    if total_tokens > max_tokens:  # keep the most active tokens; the cut is reported, not hidden
        keep = sorted(by_token, key=lambda k: -len(by_token[k]))[:max_tokens]
        by_token = {k: by_token[k] for k in keep}
    # observed prices of these tokens from every stored source (smart-money trades + synced wallet trades)
    series: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for key, rows in by_token.items():
        series[key] = [(t["traded_at"].timestamp(), t["price_usd"]) for t in rows if t.get("price_usd")]
    token_addrs = {k.split(":", 1)[1] for k in by_token}
    wt = (await session.execute(select(WalletTrade.chain, WalletTrade.token_address, WalletTrade.traded_at, WalletTrade.price_usd).where(
        WalletTrade.token_address.in_(list(token_addrs)) if token_addrs else False, WalletTrade.price_usd.is_not(None),
        WalletTrade.traded_at >= start - timedelta(hours=window_hours)))).all()
    for c, token, at, price in wt:
        key = f"{c}:{token}"
        if key in series and price:
            series[key].append((_aware(at).timestamp(), float(price)))
    for k in series:
        series[k].sort()
    wallets = {t["wallet"] for rows in by_token.values() for t in rows}
    signals, baseline = replay(by_token, start, now, window_hours, min_level, min_independent, cooldown_hours,
                               weights_fn=await _weights_fn(session, wallets))
    delay = entry_delay_minutes * 60
    ev_signals = evaluate_points(signals, series, now, delay, cost_pct)
    ev_base = evaluate_points(baseline, series, now, delay, cost_pct)
    oldest = await session.scalar(select(func.min(SmartMoneyTrade.traded_at)))
    summary = summarize(ev_signals, ev_base)
    return {
        "params": {"days": days, "chain": chain, "window_hours": window_hours, "min_level": min_level,
                   "min_independent": min_independent, "cooldown_hours": cooldown_hours,
                   "entry_delay_minutes": entry_delay_minutes, "cost_pct": cost_pct},
        "coverage": {"history_starts_at": _aware(oldest) if oldest else None, "tokens_in_history": total_tokens,
                     "tokens_replayed": len(by_token), "stored_trades_used": len(trades),
                     "requested_days": days,
                     "history_days": round((now - _aware(oldest)).total_seconds() / 86400, 2) if oldest else 0},
        "signals_found": len(ev_signals), "baseline_points": len(ev_base), "summary": summary,
        "signals": [{k: v for k, v in s.items() if k in ("token", "symbol", "chain", "at", "level", "score", "independent",
                                                         "entry_price", "ret_1h", "ret_6h", "ret_24h", "max_drawdown", "max_gain")}
                    for s in sorted(ev_signals, key=lambda s: s["at"], reverse=True)[:100]],
        "method": [
            "Each signal uses only trades up to its own time; wallet weights use only track records computed before it.",
            "Clusters are not used in the backtest (stored clusters are built from today's data and would look ahead).",
            f"Entry = first observed price >= {entry_delay_minutes:g} min after the signal; returns are net of {cost_pct:g}% round-trip cost.",
            "Prices are observed trade prices (smart-money and synced wallet trades), not candles: sparse for quiet tokens.",
            "Every token in the stored history is replayed, dead ones included; signals without a price are nodata and "
            "win_rate_floor counts them as losses.",
        ],
        "limitations": [
            "History is only as long as this app has been collecting (coverage.history_days).",
            "Small samples are noise: judge a hit rate only next to `evaluated` and `lift_vs_baseline`.",
            "Not financial advice; past results do not predict future ones.",
        ],
    }
