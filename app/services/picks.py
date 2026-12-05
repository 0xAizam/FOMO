"""Token picks: the radar's own recommendations with targets and a stop, checked afterwards, and learned from.

* ``generate``  (worker) - candidates from the hot list that smart money is buying; every kind of stored data feeds the score
  (consensus, good-trader database, net flow, liquidity, risk flags / risk engine, holder structure, own snapshot history, momentum).
* ``evaluate_open`` (worker) - follows each open pick with candles that opened after its entry; target, stop or expiry closes it.
* ``relearn`` (worker) - closed picks adjust the evidence weights, targets, stop and the minimum score (see ``analyzers/picks.learn``).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import picks as pk
from app.config.settings import Settings
from app.database.models import Pick, SmartMoneyTrade
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import intelligence as intel
from app.services import token_history, trader_db
from app.services.charts import normalize_candles
from app.services.safety import cache_key
from app.services.smart_money import SECURITY_KEY, load_snapshot, save_snapshot, stock_predicate
from app.services.wallet_intel import _aware, _dec

LOGGER = logging.getLogger(__name__)
MODEL_KEY = "pick_model"
LEVELS_KEY = "pick_levels_method"   # which way of setting targets / stop won on our own closed picks
LEVELS_MIN_PICKS = 20               # closed picks with both results before the radar switches method
HOT_KEY = "hot_tokens"
MAX_OPEN = 12
MAX_NEW_PER_PASS = 3
REPEAT_AFTER = timedelta(hours=24)
MAX_PRICE_AGE = timedelta(minutes=20)
FRESH_ENTRY_AGE = timedelta(minutes=5)


async def get_model(session: AsyncSession) -> dict[str, Any]:
    stored, _ = await load_snapshot(session, MODEL_KEY)
    stored = stored or {}
    if int(stored.get("closed", 0)) < 10:                    # nothing learned yet: always use the current defaults, never a stale stored copy
        return {**pk.DEFAULT_MODEL, "version": stored.get("version", 0), "closed": stored.get("closed", 0), "lessons": stored.get("lessons", {})}
    return {**pk.DEFAULT_MODEL, **stored}


def _f(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def dev_features(report: dict[str, Any]) -> dict[str, Any]:
    """Rug and developer facts from an inspection report (only the ones GMGN actually returned)."""
    dev, stats, sec = report.get("dev") or {}, report.get("stats") or {}, report.get("security") or {}
    found = {
        "creator_hold_rate": _f(stats.get("creator_hold_rate")), "entrapment_rate": _f(stats.get("entrapment_rate")),
        "image_dup_count": _f(dev.get("image_dup_count")), "creator_created_count": _f(dev.get("created_count")),
        "creator_status": dev.get("status"), "dev_cto": dev.get("cto"), "rug_ratio": _f(sec.get("rug_ratio")),
        "sniper70_hold_rate": _f(stats.get("sniper70_hold_rate")), "bot_degen_rate": _f(stats.get("bot_degen_rate")),
    }
    return {k: v for k, v in found.items() if v is not None}


async def smart_buys(session: AsyncSession, chain: str, token: str, now: datetime, hours: int = 24) -> list[tuple[float, float]]:
    """(price, usd) of the smart-money / KOL buys of this token in the last day: what the smart wallets paid."""
    rows = (await session.execute(select(SmartMoneyTrade.price_usd, SmartMoneyTrade.amount_usd).where(
        SmartMoneyTrade.chain == chain, SmartMoneyTrade.token_address == token, SmartMoneyTrade.side == "buy",
        SmartMoneyTrade.traded_at >= now - timedelta(hours=hours), SmartMoneyTrade.traded_at <= now))).all()
    return [(float(price), float(usd)) for price, usd in rows if price and usd and float(price) > 0 and float(usd) > 0]


async def build_features(session: AsyncSession, row: dict[str, Any], consensus: dict[str, Any], good: set[str], now: datetime) -> dict[str, Any]:
    chain, token = row["chain"], row["address"]
    c = consensus.get("consensus") or {}
    buyers = set(c.get("buyer_list") or [])
    analysis = await token_history.analysis(session, chain, token, now)
    removal = (analysis.get("liquidity_removal") or {}).get("status")
    growth = (analysis.get("holder_growth") or {}).get("status")
    return {
        "chain": chain, "token_address": token, "symbol": row.get("symbol"), "entry_price": _f(row.get("price_usd")),
        "liquidity_usd": _f(row.get("liquidity_usd")), "market_cap_usd": _f(row.get("market_cap_usd")), "holders": row.get("holders"),
        "change_1h": _f(row.get("change_1h")), "change_5m": _f(row.get("change_5m")), "is_honeypot": bool(row.get("is_honeypot")),
        "is_wash_trading": bool(row.get("is_wash_trading")), "top10_holder_rate": _f(row.get("top10_holder_rate")),
        "bundler_rate": _f(row.get("bundler_rate")), "sniper_count": row.get("sniper_count"), "rug_ratio": _f(row.get("rug_ratio")),
        "consensus_score": _f(c.get("score")), "consensus_level": c.get("level"), "independent_buyers": c.get("independent_buyers"),
        "buy_usd": _f(c.get("buy_usd")), "sell_usd": _f(c.get("sell_usd")),
        "net_usd": (_f(c.get("buy_usd")) or 0) - (_f(c.get("sell_usd")) or 0) if c else None,
        "good_trader_buyers": len(buyers & good) if c else None, "good_trader_wallets": sorted(buyers & good)[:10],
        "history_snapshots": analysis.get("snapshots"), "liquidity_removal": removal if removal in ("confirmed", "potential") else None,
        "holder_growth": "abnormal" if growth == "potential" else growth, "liquidity_trend_ok": removal == "passed",
        "risk_score": None, "risk_level": None,
    }


def _reasons(f: dict[str, Any], scored: dict[str, Any]) -> list[str]:
    out = []
    if f.get("independent_buyers"):
        out.append(f"{f['independent_buyers']} independent smart-money wallets bought (consensus {f.get('consensus_level')}, score {f.get('consensus_score')})")
    if f.get("good_trader_buyers"):
        out.append(f"{f['good_trader_buyers']} wallet(s) from the good-trader database are in it")
    if f.get("net_usd") is not None and f.get("buy_usd"):
        out.append(f"smart money net +${f['net_usd']:,.0f} (bought ${f['buy_usd']:,.0f})")
    if f.get("liquidity_usd"):
        out.append(f"liquidity ${f['liquidity_usd']:,.0f}")
    if f.get("change_1h") is not None:
        out.append(f"1h change {f['change_1h']:+.0f}% - " + ("still early" if f["change_1h"] < 40 else "already moving"))
    if f.get("risk_score") is not None:
        out.append(f"risk score {f['risk_score']}")
    out += [f"no data for: {name}" for name in scored["missing"]]
    return out


async def generate(session: AsyncSession, settings: Settings, now: datetime | None = None, client: GmgnClient | None = None, notifier: Any = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    stats = {"considered": 0, "created": 0, "blocked": 0, "below_score": 0}
    rows, at = await load_snapshot(session, HOT_KEY)
    if not rows or at is None or now - _aware(at) > MAX_PRICE_AGE:
        return {**stats, "note": "hot-token snapshot missing or older than 20 minutes: no picks without a fresh price"}
    model = await get_model(session)
    open_picks = (await session.scalars(select(Pick).where(Pick.status == "open"))).all()
    if len(open_picks) >= MAX_OPEN:
        return {**stats, "note": f"{MAX_OPEN} picks are already open"}
    busy = {(p.chain, p.token_address.lower()) for p in open_picks}
    recent = {(p.chain, p.token_address.lower()) for p in (await session.scalars(select(Pick).where(Pick.created_at >= now - REPEAT_AFTER))).all()}
    blocked, _ = await load_snapshot(session, SECURITY_KEY)
    blocked = blocked or {}
    hidden = await stock_predicate(session, settings)
    good: dict[str, set[str]] = {}
    for g in await trader_db.good_traders(session, None, qualifies_only=True):
        good.setdefault(g["chain"], set()).add(g["wallet"])
    ranked = []
    for row in rows:
        chain, token = row.get("chain"), str(row.get("address") or "")
        if not chain or not token or (chain, token.lower()) in busy | recent or hidden(chain, row.get("symbol"), token):
            continue
        if ((row.get("smart_money") or {}).get("buyers") or 0) < 2:
            continue
        stats["considered"] += 1
        consensus = await intel.token_consensus(session, chain, token, 24, now)
        f = await build_features(session, row, consensus, good.get(chain, set()), now)
        f["blocked"] = (blocked.get(cache_key(chain, token)) or {}).get("status") == "blocked"
        if pk.gate(f):
            stats["blocked"] += 1
            continue
        ranked.append((pk.score_pick(f, model)["score"], f))
    ranked.sort(key=lambda x: -x[0])
    fresh: list[Pick] = []
    for _, f in ranked[:4]:                                          # only the shortlist costs live requests
        if stats["created"] >= MAX_NEW_PER_PASS or len(open_picks) + stats["created"] >= MAX_OPEN:
            break
        live_price = None
        if client is not None:
            try:
                from app.services.inspector import inspect_token

                report = await inspect_token(client, settings, f["token_address"], f["chain"])
                f.update({k: v for k, v in dev_features(report).items() if f.get(k) is None})
                engine = await intel.token_risk_engine(session, report, now)
                f["risk_score"], f["risk_level"] = engine["overall"], engine["level"]
                live_price = _f(report.get("price_usd"))
            except Exception as exc:
                LOGGER.debug("pick risk check unavailable: %s", exc)
        # The entry must be the price at creation: judging from a snapshot price up to 20 minutes old counted moves that happened
        # before the pick existed (inflated wins). Live price first; a snapshot price only when it is at most 5 minutes old.
        if live_price and live_price > 0:
            f["entry_price"], f["entry_source"] = live_price, "live price at creation"
        elif now - _aware(at) <= FRESH_ENTRY_AGE:
            f["entry_source"] = "hot-token snapshot"
        else:
            stats["stale_price"] = stats.get("stale_price", 0) + 1
            continue
        premium = pk.entry_premium(f["entry_price"], await smart_buys(session, f["chain"], f["token_address"], now))
        if premium is not None:
            f["entry_premium"] = round(premium, 3)
        if pk.gate(f):
            stats["blocked"] += 1
            if pk.dev_rug_reasons(f):
                stats["dev_rug"] = stats.get("dev_rug", 0) + 1
                LOGGER.info("pick skipped %s: %s", f.get("symbol") or f["token_address"][:8], "; ".join(pk.dev_rug_reasons(f)))
            continue
        scored = pk.score_pick(f, model)
        if scored["score"] < float(model["min_score"]):
            stats["below_score"] += 1
            continue
        candles = None
        if client is not None and f["chain"] in settings.gmgn_chain_list:
            try:   # the token's own last 24h of 5-minute candles: support, resistance and volatility for the chart levels
                candles = normalize_candles(await client.market_kline(f["chain"], f["token_address"], "5m",
                                                                      since=int((now - timedelta(hours=24)).timestamp()), until=int(now.timestamp())))
            except GmgnProviderError as exc:
                LOGGER.debug("pick candles unavailable: %s", exc)
        veto = pk.chart_veto(candles)
        if veto:   # the chart itself says "not now"
            stats["chart_veto"] = stats.get("chart_veto", 0) + 1
            LOGGER.info("pick skipped %s: %s", f.get("symbol") or f["token_address"][:8], "; ".join(veto))
            continue
        ratio = pk.volume_ratio(candles)
        f["volume_ratio"] = None if ratio is None else round(ratio, 2)
        if ratio is not None and ratio < pk.MIN_VOLUME_RATIO:   # the crowd already left this token
            stats["volume_collapse"] = stats.get("volume_collapse", 0) + 1
            LOGGER.info("pick skipped %s: volume fell to %.0f%% of the 5 hours before", f.get("symbol") or f["token_address"][:8], ratio * 100)
            continue
        planned = pk.plan_levels(f["entry_price"], f.get("risk_score"), model, candles)
        learned = {k: planned["baseline"][k] for k in ("target1", "target2", "stop")}
        chart = None if planned.get("reject") or planned["evidence"]["method"] != "chart" else {k: planned[k] for k in ("target1", "target2", "stop")}
        method = await levels_method(session)
        if method == "chart":
            if planned.get("reject"):           # the chart says no sane stop / target exists for this token right now
                stats["poor_levels"] = stats.get("poor_levels", 0) + 1
                LOGGER.info("pick skipped %s: %s", f.get("symbol") or f["token_address"][:8], planned["reject"])
                continue
            levels, alt, alt_name = planned, (learned if chart else None), "learned"
            f["levels"] = planned["evidence"]
        else:
            levels, alt, alt_name = learned, chart, "chart"
            f["levels"] = {"method": "learned", **{k: LEARNED_WHY.format(pct=abs(learned[k] / f["entry_price"] - 1) * 100) for k in ("stop", "target1", "target2")}}
            f["chart_levels"] = planned["evidence"]          # what this token's chart said, kept for the comparison
        if alt:   # the other method on the same pick, judged in the background on the same candles
            f["alt_levels"], f["alt_method"] = alt, alt_name
        f["_missing"] = scored["missing"]
        pick = Pick(
            chain=f["chain"], token_address=f["token_address"], token_symbol=f.get("symbol"), created_at=now, score=_dec(scored["score"]),
            entry_price=_dec(f["entry_price"]), target1=_dec(levels["target1"]), target2=_dec(levels["target2"]), stop=_dec(levels["stop"]),
            horizon_hours=pk.HORIZON_HOURS, features=f, contributions=scored["contributions"], reasons=_reasons(f, scored),
            model_version=int(model.get("version", 0)))
        session.add(pick)
        fresh.append(pick)
        stats["created"] += 1
    await session.commit()
    await _announce(notifier, fresh, "new")
    return stats


def _plan(first: datetime, now: datetime, horizon_hours: float) -> tuple[str, int, int]:
    """Candle size by the age of the oldest pick of the token: 1 minute while young (fast reaction), coarser as it ages."""
    end = min(now.timestamp(), first.timestamp() + horizon_hours * 3600)
    age = now.timestamp() - first.timestamp()
    name, seconds = ("1m", 60) if age <= 3 * 3600 else ("5m", 300) if age <= 12 * 3600 else ("15m", 900)
    return name, seconds, int(end)


async def evaluate_open(session: AsyncSession, client: GmgnClient, settings: Settings, budget: int, now: datetime | None = None, notifier: Any = None) -> dict[str, int]:
    """Check open picks against candles; closes the ones whose target, stop or horizon was reached and writes a lesson for each loss."""
    now = now or datetime.now(UTC)
    picks = (await session.scalars(select(Pick).where(Pick.status == "open").order_by(Pick.created_at))).all()
    # closed picks whose learned-levels comparison is still running (within their horizon)
    shadow = [p for p in (await session.scalars(select(Pick).where(
        Pick.status == "closed", Pick.created_at >= now - timedelta(hours=pk.HORIZON_HOURS + 12)))).all() if needs_alt(p)]
    by_token: dict[tuple[str, str], list[Pick]] = defaultdict(list)
    for p in [*picks, *shadow]:
        if _aware(p.created_at) + timedelta(minutes=10) <= now:
            by_token[(p.chain, p.token_address)].append(p)
    requests = closed = 0
    just_closed: list[Pick] = []
    ordered = sorted(by_token.items(), key=lambda kv: (kv[1][0].evaluated_through or kv[1][0].created_at).timestamp() if kv[1][0].evaluated_through else 0)
    for (chain, token), group in ordered:
        if requests >= budget:
            break
        first = min(_aware(p.created_at) for p in group)
        name, seconds, until = _plan(first, now, max(p.horizon_hours for p in group))
        candles = None
        if chain in settings.gmgn_chain_list:
            requests += 1
            try:
                candles = normalize_candles(await client.market_kline(chain, token, name, since=int(first.timestamp()), until=until))
            except GmgnProviderError as exc:
                if "rate limit" in str(exc).lower() or "queue is full" in str(exc).lower():
                    break
        if candles is None:
            # no price data at all: once the horizon is 12 hours past, close it as "nodata" so it stops holding an open slot
            for p in group:
                if p.evaluated_through is None and now >= _aware(p.created_at) + timedelta(hours=p.horizon_hours + 12) and apply_evaluation(p, [], seconds, now):
                    closed += 1
                    just_closed.append(p)
            continue
        for p in group:
            if p.status == "closed":
                judge_alt(p, candles, seconds, now)
            elif apply_evaluation(p, candles, seconds, now):
                closed += 1
                just_closed.append(p)
    await session.commit()
    if closed:
        for p in just_closed:
            await ensure_story(session, p)
        await relearn(session, now)
        await _announce(notifier, just_closed, "result")
    return {"requests": requests, "closed": closed}


async def check_smart_exits(session: AsyncSession, now: datetime | None = None, notifier: Any = None) -> int:
    """Warn once when several smart-money wallets sell the token of a still-open pick. The pick is not closed (its result stays the
    chart's verdict); the warning and what the wallets sold are stored with it, so the radar can later measure how often it was right."""
    now = now or datetime.now(UTC)
    warned: list[Pick] = []
    for p in (await session.scalars(select(Pick).where(Pick.status == "open"))).all():
        if (p.features or {}).get("smart_exit"):
            continue
        rows = (await session.execute(select(SmartMoneyTrade.wallet, SmartMoneyTrade.amount_usd).where(
            SmartMoneyTrade.chain == p.chain, SmartMoneyTrade.token_address == p.token_address, SmartMoneyTrade.side == "sell",
            SmartMoneyTrade.traded_at > _aware(p.created_at)))).all()
        found = pk.smart_exit([(w, float(usd or 0)) for w, usd in rows], (p.features or {}).get("buy_usd"))
        if found:
            p.features = {**(p.features or {}), "smart_exit": {**found, "at": now.isoformat()}}
            warned.append(p)
    if warned:
        await session.commit()
        await _announce(notifier, warned, "exit")
    return len(warned)


async def replay_gates(session: AsyncSession) -> dict[str, Any]:
    """Today's gates applied to every judged pick with the facts stored at its creation: which picks they would have refused and what
    those picks did. Facts a pick did not store (older picks have no developer data) are simply not judged. Use it before trusting a new gate."""
    rows = (await session.scalars(select(Pick).where(Pick.status == "closed", Pick.win.is_not(None)).order_by(Pick.id))).all()

    def summary(items: list[Pick]) -> dict[str, Any]:
        wins = sum(1 for p in items if p.win)
        returns = [float(p.realised_return) for p in items if p.realised_return is not None]
        return {"picks": len(items), "wins": wins, "win_rate": round(wins / len(items), 3) if items else None,
                "avg_return": round(sum(returns) / len(returns), 4) if returns else None}

    refused = {p.id: pk.gate(p.features or {}) for p in rows}
    return {"all": summary(rows), "kept": summary([p for p in rows if not refused[p.id]]), "refused": summary([p for p in rows if refused[p.id]]),
            "refused_picks": [{"id": p.id, "symbol": p.token_symbol, "result": p.result, "reasons": refused[p.id]} for p in rows if refused[p.id]]}


def apply_evaluation(p: Pick, candles: list[dict[str, float]], resolution: int, now: datetime) -> bool:
    entry = float(p.entry_price)
    levels = {"target1": float(p.target1), "target2": float(p.target2), "stop": float(p.stop)}
    created = _aware(p.created_at)
    out = pk.evaluate_pick(created.timestamp(), levels, entry, candles, now.timestamp(), resolution, p.horizon_hours)
    for key in ("max_price", "min_price", "final_price"):
        if out[key] is not None:
            setattr(p, key, _dec(out[key]))
    p.evaluated_through = datetime.fromtimestamp(max(c["t"] + resolution for c in candles), UTC) if candles else p.evaluated_through
    if out["status"] != "closed":
        return False
    p.status, p.result = "closed", out["result"]
    p.closed_at = datetime.fromtimestamp(out["hit_at"], UTC) if out.get("hit_at") else now
    p.win = pk.is_win(out["result"], out.get("expired_win"))
    r = pk.realised_return(out["result"], entry, levels, out["final_price"])
    p.realised_return = _dec(r) if r is not None else None
    judge_alt(p, candles, resolution, now)
    if p.win is False:
        hours = (_aware(p.closed_at) - created).total_seconds() / 3600
        p.lesson = pk.lesson(p.features or {}, out, entry, hours)
    return True


LEARNED_WHY = "learned from how earlier picks moved ({pct:.0f}%); this token's chart levels are judged alongside"


def needs_alt(p: Pick) -> bool:
    f = p.features or {}
    return bool(f.get("alt_levels")) and "alt_win" not in f


def judge_alt(p: Pick, candles: list[dict[str, float]], resolution: int, now: datetime) -> None:
    """The same pick judged with the other way of setting levels (chart-adjusted or learned) on the same candles: over many
    picks this shows which way wins more often. It may finish later than the pick itself; it is then judged again later."""
    if not needs_alt(p):
        return
    entry, alt = float(p.entry_price), p.features["alt_levels"]
    b = pk.evaluate_pick(_aware(p.created_at).timestamp(), alt, entry, candles, now.timestamp(), resolution, p.horizon_hours)
    if b["status"] == "closed":
        p.features = {**p.features, "alt_result": b["result"], "alt_win": pk.is_win(b["result"], b.get("expired_win")),
                      "alt_return": pk.realised_return(b["result"], entry, alt, b["final_price"])}


async def relearn(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    closed = (await session.scalars(select(Pick).where(Pick.status == "closed").order_by(Pick.created_at.desc()).limit(500))).all()
    items = []
    for p in closed:
        entry = float(p.entry_price)
        items.append({"win": p.win, "contributions": p.contributions or [], "score": float(p.score), "lesson": p.lesson or [],
                      "max_gain": (float(p.max_price) / entry - 1) if p.max_price else None,
                      "max_loss": (1 - float(p.min_price) / entry) if p.min_price else None,
                      "realised": float(p.realised_return) if p.realised_return is not None else None})
    model = pk.learn(items, await get_model(session))
    model["learned_at"] = (now or datetime.now(UTC)).isoformat()
    await save_snapshot(session, MODEL_KEY, model)
    await save_snapshot(session, LEVELS_KEY, compare_levels(closed))
    return model


def compare_levels(closed: list[Pick]) -> dict[str, Any]:
    """Chart-adjusted levels vs the learned levels on the SAME closed picks (one used live, the other judged alongside).
    Win rate decides (it is what matters most here), the average return breaks a tie. Until LEVELS_MIN_PICKS picks have
    both results the chart levels stay (every pick gets its own levels). A replay of 22 stored signals showed no clear difference."""
    def result(p: Pick, method: str) -> tuple[bool | None, float]:
        f = p.features or {}
        live = (f.get("levels") or {}).get("method", "learned")
        if live == method:
            return p.win, float(p.realised_return or 0)
        return (f.get("alt_win"), float(f.get("alt_return") or 0)) if f.get("alt_method") == method else (None, 0.0)

    both = [p for p in closed if p.win is not None and (p.features or {}).get("alt_win") is not None]
    n = len(both)
    out: dict[str, Any] = {"method": DEFAULT_LEVELS, "picks": n}
    if not n:
        return {**out, "note": "no closed pick judged both ways yet"}
    chart, learned = [result(p, "chart") for p in both], [result(p, "learned") for p in both]
    cw, lw = sum(1 for w, _ in chart if w), sum(1 for w, _ in learned if w)
    cr, lr = sum(r for _, r in chart) / n, sum(r for _, r in learned) / n
    out.update(chart_win_rate=round(cw / n, 3), learned_win_rate=round(lw / n, 3), chart_avg_return=round(cr, 4), learned_avg_return=round(lr, 4))
    if n >= LEVELS_MIN_PICKS:
        out["method"] = "chart" if (cw > lw or (cw == lw and cr > lr)) else "learned"
        out["note"] = f"after {n} picks judged both ways the {'chart-adjusted' if out['method'] == 'chart' else 'learned'} levels did better"
    else:
        out["note"] = f"{n}/{LEVELS_MIN_PICKS} picks judged both ways; the {DEFAULT_LEVELS} levels stay until then"
    return out


DEFAULT_LEVELS = "chart"   # per-token levels from the chart; the learned ones are judged alongside and take over only if they win more


async def levels_method(session: AsyncSession) -> str:
    stored, _ = await load_snapshot(session, LEVELS_KEY)
    return (stored or {}).get("method", DEFAULT_LEVELS)


async def _announce(notifier: Any, picks: list[Pick], kind: str) -> None:
    """Send each new pick (full evidence) or result to the Telegram hub. A failed send never affects the stored pick."""
    if notifier is None:
        return
    from app.services import token_socials
    from app.telegram.formatter import format_pick_message, format_pick_result, format_smart_exit
    from app.telegram.formatter_fa import (
        format_pick_message_fa,
        format_pick_result_fa,
        format_smart_exit_fa,
    )

    await token_socials.prefetch([(p.chain, p.token_address) for p in picks])
    for p in picks:
        try:
            d = pick_dict(p, full=True)
            if kind == "exit":
                text, fa = format_smart_exit(d), format_smart_exit_fa(d)
            else:
                text = format_pick_message(d, d["features"]) if kind == "new" else format_pick_result(d)
                fa = format_pick_message_fa(d, d["features"]) if kind == "new" else format_pick_result_fa(d)
            await notifier.send(text, html=True, token=(p.chain, p.token_address), fa=fa)
        except Exception:
            LOGGER.exception("could not announce pick %s", p.id)


def pick_dict(p: Pick, price: float | None = None, full: bool = False) -> dict[str, Any]:
    def f(v):
        return float(v) if v is not None else None

    entry = float(p.entry_price)
    out = {"id": p.id, "chain": p.chain, "token_address": p.token_address, "symbol": p.token_symbol, "created_at": _aware(p.created_at),
           "score": f(p.score), "entry_price": entry, "target1": f(p.target1), "target2": f(p.target2), "stop": f(p.stop),
           "target1_pct": round(float(p.target1) / entry - 1, 4), "target2_pct": round(float(p.target2) / entry - 1, 4), "stop_pct": round(float(p.stop) / entry - 1, 4),
           "horizon_hours": p.horizon_hours, "status": p.status, "result": p.result, "win": p.win, "realised_return": f(p.realised_return),
           "max_price": f(p.max_price), "min_price": f(p.min_price), "closed_at": _aware(p.closed_at), "reasons": p.reasons or [],
           "contributions": p.contributions or [], "lesson": p.lesson or [], "model_version": p.model_version,
           "good_trader_wallets": (p.features or {}).get("good_trader_wallets", []), "risk_score": (p.features or {}).get("risk_score")}
    if full:
        out["features"] = p.features or {}
        out["story"] = p.story
    if price is None and p.status == "open" and p.final_price is not None:
        price = float(p.final_price)
    if price:
        out["current_price"], out["current_return"] = price, round(price / entry - 1, 4)
    return out


async def track_record(session: AsyncSession) -> dict[str, Any]:
    rows = (await session.scalars(select(Pick))).all()
    judged = [p for p in rows if p.win is not None]
    wins = sum(1 for p in judged if p.win)
    rets = [float(p.realised_return) for p in judged if p.realised_return is not None]
    buckets: dict[str, list[bool]] = defaultdict(list)
    for p in judged:
        s = float(p.score)
        buckets["80+" if s >= 80 else "70-80" if s >= 70 else "60-70" if s >= 60 else "<60"].append(bool(p.win))
    model = await get_model(session)
    n = len(judged)
    return {
        "picks_total": len(rows), "open": sum(1 for p in rows if p.status == "open"), "judged": n, "wins": wins,
        "win_rate": round(wins / n, 4) if n else None, "avg_realised_return": round(sum(rets) / len(rets), 4) if rets else None,
        "total_return_one_unit_each": round(sum(rets), 4) if rets else None, "by_result": {r: sum(1 for p in rows if p.result == r) for r in ("target2", "target1", "stopped", "expired", "nodata")},
        "by_score": {k: {"n": len(v), "win_rate": round(sum(v) / len(v), 3)} for k, v in sorted(buckets.items())},
        "model": {k: model.get(k) for k in ("version", "min_score", "target1", "target2", "stop", "weights", "lessons", "note", "learned_at")},
        "levels": (await load_snapshot(session, LEVELS_KEY))[0] or {"method": DEFAULT_LEVELS, "picks": 0},
        "note": ("Small samples say little." if n < 30 else "") + " Returns assume exits exactly at target/stop with a 3% round-trip cost; real slippage on thin tokens is worse. Not financial advice.",
    }


async def build_after(session: AsyncSession, p: Pick, end: datetime | None = None) -> dict[str, Any]:
    """What the stored data shows between the entry and the close (or now): smart-money flow, liquidity and holders."""
    from app.database.models import SmartMoneyTrade, TokenSnapshot

    start, end = _aware(p.created_at), end or _aware(p.closed_at) or datetime.now(UTC)
    trades = (await session.scalars(select(SmartMoneyTrade).where(
        SmartMoneyTrade.chain == p.chain, SmartMoneyTrade.token_address == p.token_address, SmartMoneyTrade.traded_at > start, SmartMoneyTrade.traded_at <= end))).all()
    sells = [t for t in trades if t.side == "sell"]
    snaps = (await session.scalars(select(TokenSnapshot).where(
        TokenSnapshot.chain == p.chain, TokenSnapshot.token_address == p.token_address, TokenSnapshot.at >= start - timedelta(minutes=15),
        TokenSnapshot.at <= end).order_by(TokenSnapshot.at))).all()
    liq = [float(s.liquidity_usd) for s in snaps if s.liquidity_usd is not None]
    holders = [s.holders for s in snaps if s.holders]
    return {"smart_buy_usd": sum(float(t.amount_usd or 0) for t in trades if t.side == "buy"), "smart_sell_usd": sum(float(t.amount_usd or 0) for t in sells),
            "smart_sellers": len({t.wallet for t in sells}), "liquidity_first": liq[0] if liq else None, "liquidity_min": min(liq) if liq else None,
            "liquidity_last": liq[-1] if liq else None, "holders_first": holders[0] if holders else None, "holders_last": holders[-1] if holders else None,
            "snapshots": len(snaps)}


async def ensure_story(session: AsyncSession, p: Pick, force: bool = False) -> dict[str, Any]:
    """The post-mortem of a pick, written once when it closes and stored (snapshots are pruned after 14 days). Open picks get a live one, not stored."""
    if p.story and not force and p.status == "closed":
        return p.story
    created, closed = _aware(p.created_at), _aware(p.closed_at)
    data = {"entry": float(p.entry_price), "target1": float(p.target1), "target2": float(p.target2), "stop": float(p.stop), "result": p.result,
            "hours_to_close": (closed - created).total_seconds() / 3600 if closed else None,
            "max_price": float(p.max_price) if p.max_price else None, "min_price": float(p.min_price) if p.min_price else None,
            "final_price": float(p.final_price) if p.final_price else None, "features": p.features or {}, "contributions": p.contributions or []}
    story = pk.postmortem(data, await build_after(session, p))
    story["generated_at"] = datetime.now(UTC).isoformat()
    if p.status == "closed":
        p.story = story
        await session.commit()
    return story


async def history(session: AsyncSession, kind: str = "all", outcome: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Every pick and consensus signal, newest first, in one list: what it was, how it ended, in one line."""
    from app.database.models import Signal
    from app.services.signals import signal_dict

    items: list[dict[str, Any]] = []
    if kind in ("all", "picks"):
        for p in (await session.scalars(select(Pick))).all():
            d = pick_dict(p)
            res = d["result"]
            out = "open" if p.status == "open" else "win" if d["win"] else "loss" if d["win"] is False else "nodata"
            summary = {"target1": "target 1 reached", "target2": "target 2 reached", "stopped": "stop hit", "expired": "time window ended", "nodata": "no price data"}.get(res, "open")
            items.append({"kind": "pick", "id": p.id, "at": d["created_at"], "chain": p.chain, "token_address": p.token_address, "symbol": p.token_symbol, "score": d["score"],
                          "entry_price": d["entry_price"], "outcome": out, "result": res, "summary": summary, "return": d["realised_return"] if p.status == "closed" else d.get("current_return"),
                          "closed_at": d["closed_at"], "reasons": d["reasons"][:3], "lesson": d["lesson"]})
    if kind in ("all", "signals"):
        for s in (await session.scalars(select(Signal))).all():
            d = signal_dict(s)
            best = next((d[k] for k in ("return_24h", "return_6h", "return_1h", "return_15m") if d[k] is not None), None)
            out = "open" if s.status in ("pending", "partial") and best is None else "nodata" if best is None else "win" if best > 0 else "loss"
            items.append({"kind": "signal", "id": s.id, "at": d["detected_at"], "chain": s.chain, "token_address": s.token_address, "symbol": s.token_symbol, "score": d["score"],
                          "level": d["level"], "independent_buyers": d["independent_buyers"], "entry_price": d["entry_price"], "outcome": out, "result": d["status"],
                          "summary": ("best evaluated horizon: " + ("%+.0f%%" % (best * 100)) if best is not None else "not evaluated yet"), "return": best,
                          "max_gain": d["max_gain"], "max_drawdown": d["max_drawdown"], "reasons": d["reasons"][:3]})
    if outcome:
        items = [i for i in items if i["outcome"] == outcome]
    items.sort(key=lambda i: i["at"], reverse=True)
    wins, losses = sum(1 for i in items if i["outcome"] == "win"), sum(1 for i in items if i["outcome"] == "loss")
    return {"total": len(items), "wins": wins, "losses": losses, "items": items[offset:offset + limit]}
