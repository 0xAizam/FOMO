"""Elysium, end to end, without GMGN: tokens, holders, wallet trades and the traders that do well there.

Sources (each number says where it came from; nothing is invented):

* token list, price, liquidity, volume, buy/sell counts: GeckoTerminal pools (``chain_catalog``);
* name, decimals, total supply, holder count: the Elyscan explorer API (user's key), recorded over time so holder growth is known;
* wallet trades: GeckoTerminal's per-pool trade feed (signer wallet, direction, USD), trades of at least ``MIN_TRADE_USD`` on the
  deepest pool of the most traded tokens, stored in ``chain_trades``;
* chain head / liveness: Elysium JSON-RPC.

Limits, said plainly: only trades of the stored pools and above the USD floor are seen, and only since collection started, so a
wallet's profit is "on the trades we saw". A wallet that sells more than we saw it buy is flagged (partial history), never counted
as a full win.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import ChainTrade, TokenSnapshot
from app.providers.elysium import ElysiumClient, ElysiumError
from app.services import chain_catalog
from app.services.smart_money import load_snapshot, save_snapshot

LOGGER = logging.getLogger(__name__)

CHAIN = "elysium"
MIN_TRADE_USD = 100
INFO_KEY = "elysium_tokens"   # Elyscan summaries per token
STATE_KEY = "elysium_state"   # source health and coverage
KEEP_DAYS = 30
# a trader "qualifies" on Elysium only with enough closed positions seen
GOOD_MIN_CLOSED, GOOD_MIN_WIN_RATE, GOOD_MIN_BOUGHT = 5, 0.55, 500.0


def _f(value: Any) -> float | None:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _at(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return _aware(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def parse_trade(raw: dict[str, Any], token: str, pool: str, symbol: str | None) -> dict[str, Any] | None:
    """A GeckoTerminal trade, seen from ``token``: buy when the wallet received it, sell when it gave it away."""
    if raw.get("is_anomalous"):
        return None
    subject = token.lower()
    wallet = str(raw.get("tx_from_address") or "").lower()
    at = _at(raw.get("block_timestamp"))
    if not wallet or at is None or not raw.get("id"):
        return None
    if str(raw.get("to_token_address") or "").lower() == subject:
        side, amount, price = "buy", raw.get("to_token_amount"), raw.get("price_to_in_usd")
    elif str(raw.get("from_token_address") or "").lower() == subject:
        side, amount, price = "sell", raw.get("from_token_amount"), raw.get("price_from_in_usd")
    else:
        return None
    return {"trade_id": str(raw["id"])[:200], "chain": CHAIN, "pool": pool, "token_address": subject, "token_symbol": (symbol or "")[:60] or None,
            "wallet": wallet, "side": side, "amount": _f(amount), "amount_usd": _f(raw.get("volume_in_usd")), "price_usd": _f(price),
            "block": raw.get("block_number"), "tx_hash": raw.get("tx_hash"), "traded_at": at}


def _dec(value: float | None) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


async def catalog_rows(session: AsyncSession) -> list[dict[str, Any]]:
    return (await chain_catalog.tokens(session, CHAIN, limit=1000))["tokens"]


async def refresh_trades(session: AsyncSession, public: Any, rows: list[dict[str, Any]], max_pools: int = 40,
                         min_usd: float = MIN_TRADE_USD, now: datetime | None = None, spacing: float = 4.0, per_pass: int = 14) -> dict[str, int]:
    """New trades of the deepest pool of the ``max_pools`` most traded tokens (liquidity at least $5k).

    GeckoTerminal's free tier (about 30 requests a minute) is shared with discovery, so each pass reads at most ``per_pass`` pools,
    the ones read longest ago first, and stops early when the feed starts refusing; the rest follow in the next passes."""
    now = now or datetime.now(UTC)
    state, _ = await load_snapshot(session, STATE_KEY)
    state = dict(state or {})
    last_read: dict[str, str] = dict(state.get("pool_read") or {})
    top = sorted((r for r in rows if r.get("pool") and (r.get("liquidity_usd") or 0) >= 5000),
                 key=lambda r: -(r.get("volume_usd") or 0))[:max_pools]
    chosen = sorted(top, key=lambda r: last_read.get(r["pool"], ""))[:per_pass]
    stats = {"pools": 0, "new": 0, "failed": 0}
    misses = 0
    for i, row in enumerate(chosen):
        if i and spacing:
            await asyncio.sleep(spacing)
        raw = await public.gecko_trades(CHAIN, row["pool"], min_usd)
        if raw is None:
            stats["failed"] += 1
            misses += 1
            if misses >= 2:
                break  # throttled: leave the rest for the next pass instead of burning the shared limit
            continue
        misses = 0
        last_read[row["pool"]] = now.isoformat()
        stats["pools"] += 1
        parsed = [t for t in (parse_trade(r, row["address"], row["pool"], row.get("symbol")) for r in raw) if t]
        if not parsed:
            continue
        ids = [t["trade_id"] for t in parsed]
        known = set((await session.scalars(select(ChainTrade.trade_id).where(ChainTrade.trade_id.in_(ids)))).all())
        for t in parsed:
            if t["trade_id"] in known:
                continue
            known.add(t["trade_id"])
            session.add(ChainTrade(**{**t, "amount": _dec(t["amount"]), "amount_usd": _dec(t["amount_usd"]), "price_usd": _dec(t["price_usd"])}))
            stats["new"] += 1
        await session.commit()
    await session.execute(delete(ChainTrade).where(ChainTrade.chain == CHAIN, ChainTrade.traded_at < now - timedelta(days=KEEP_DAYS)))
    state, _ = await load_snapshot(session, STATE_KEY)  # re-read: another pass may have written it meanwhile
    state = dict(state or {})
    state["pool_read"] = {p: t for p, t in last_read.items() if p in {r["pool"] for r in top}}
    state["trades_at"] = now.isoformat()
    state["trade_pools"] = stats["pools"]
    await save_snapshot(session, STATE_KEY, state)
    await session.commit()
    return stats


async def refresh_onchain(session: AsyncSession, client: ElysiumClient, rows: list[dict[str, Any]], limit: int = 60,
                          now: datetime | None = None) -> dict[str, Any]:
    """Elyscan summaries (holders, supply, decimals) of the ``limit`` deepest tokens, recorded as token snapshots so holder growth
    is measured over time; plus the chain head from RPC."""
    now = now or datetime.now(UTC)
    info, _ = await load_snapshot(session, INFO_KEY)
    info = dict(info or {})
    state, _ = await load_snapshot(session, STATE_KEY)
    state = dict(state or {})
    done = failed = 0
    for row in sorted(rows, key=lambda r: -(r.get("liquidity_usd") or 0))[:limit]:
        address = row["address"].lower()
        try:
            data = await client.token(address)
        except ElysiumError as exc:
            failed += 1
            LOGGER.debug("elyscan token %s: %s", address, exc)
            continue
        decimals = int(data.get("decimals") or 18)
        supply_raw = _f(data.get("totalSupply"))
        supply = supply_raw / 10 ** decimals if supply_raw is not None else None
        holders = int(data["holders"]) if str(data.get("holders") or "").isdigit() else None
        info[address] = {"name": data.get("name"), "symbol": data.get("symbol"), "decimals": decimals, "total_supply": supply,
                         "holders": holders, "type": data.get("type"), "at": now.isoformat()}
        price = row.get("price_usd")
        cap = supply * price if supply and price else None
        session.add(TokenSnapshot(chain=CHAIN, token_address=address, at=now, price_usd=_dec(price), market_cap_usd=_dec(cap),
                                  liquidity_usd=_dec(row.get("liquidity_usd")), volume_usd=_dec(row.get("volume_usd")), holders=holders,
                                  source="elyscan"))
        done += 1
    try:
        state["rpc_head"], state["rpc_ok"] = await client.head(), True
    except ElysiumError as exc:
        state["rpc_ok"], state["rpc_error"] = False, str(exc)[:120]
    state.update({"onchain_at": now.isoformat(), "elyscan_ok": done > 0 or failed == 0, "elyscan_failed": failed})
    await save_snapshot(session, INFO_KEY, info)
    await save_snapshot(session, STATE_KEY, state)
    await session.commit()
    return {"tokens": done, "failed": failed, "rpc_ok": state.get("rpc_ok")}


async def _flows(session: AsyncSession, since: datetime, token: str | None = None) -> dict[str, dict[str, Any]]:
    q = select(ChainTrade.token_address, ChainTrade.side, func.count(), func.count(func.distinct(ChainTrade.wallet)), func.sum(ChainTrade.amount_usd)).where(
        ChainTrade.chain == CHAIN, ChainTrade.traded_at >= since)
    if token:
        q = q.where(ChainTrade.token_address == token)
    out: dict[str, dict[str, Any]] = defaultdict(lambda: {"buys": 0, "sells": 0, "buyers": 0, "sellers": 0, "buy_usd": 0.0, "sell_usd": 0.0})
    for addr, side, n, wallets, usd in (await session.execute(q.group_by(ChainTrade.token_address, ChainTrade.side))).all():
        f = out[addr]
        if side == "buy":
            f["buys"], f["buyers"], f["buy_usd"] = n, wallets, float(usd or 0)
        else:
            f["sells"], f["sellers"], f["sell_usd"] = n, wallets, float(usd or 0)
    for f in out.values():
        f["net_usd"] = f["buy_usd"] - f["sell_usd"]
    return dict(out)


async def _holders_then(session: AsyncSession, since: datetime) -> dict[str, tuple[datetime, int]]:
    """Earliest holder count recorded after ``since`` per token (to measure growth)."""
    rows = (await session.execute(select(TokenSnapshot.token_address, TokenSnapshot.at, TokenSnapshot.holders).where(
        TokenSnapshot.chain == CHAIN, TokenSnapshot.source == "elyscan", TokenSnapshot.holders.is_not(None),
        TokenSnapshot.at >= since).order_by(TokenSnapshot.at))).all()  # one source only: other feeds count holders differently
    first: dict[str, tuple[datetime, int]] = {}
    for addr, at, holders in rows:
        first.setdefault(addr.lower(), (_aware(at), holders))
    return first


async def wallet_book(session: AsyncSession, days: int = 7, now: datetime | None = None,
                      prices: dict[str, float] | None = None) -> dict[str, dict[str, Any]]:
    """Per wallet: what it bought and sold of each token in the window, valued at today's price.

    pnl per token = sold + still-held value - bought. When a wallet sold more than we saw it buy (it bought before collection
    started or below the USD floor), the sale is scaled down to the part we saw it buy and the position is flagged ``partial``."""
    now = now or datetime.now(UTC)
    prices = prices or {}
    trades = (await session.scalars(select(ChainTrade).where(ChainTrade.chain == CHAIN, ChainTrade.traded_at >= now - timedelta(days=days)))).all()
    pos: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {"bought_usd": 0.0, "sold_usd": 0.0, "bought": 0.0, "sold": 0.0, "trades": 0,
                                                                         "symbol": None, "last": None})
    for t in trades:
        p = pos[(t.wallet, t.token_address)]
        usd, amount = float(t.amount_usd or 0), float(t.amount or 0)
        if t.side == "buy":
            p["bought_usd"] += usd
            p["bought"] += amount
        else:
            p["sold_usd"] += usd
            p["sold"] += amount
        p["trades"] += 1
        p["symbol"] = p["symbol"] or t.token_symbol
        at = _aware(t.traded_at)
        p["last"] = max(p["last"], at) if p["last"] else at
    book: dict[str, dict[str, Any]] = {}
    for (wallet, token), p in pos.items():
        if p["bought"] <= 0:
            continue  # only sells seen: no entry to judge
        partial = p["sold"] > p["bought"] * 1.02
        sold_usd = p["sold_usd"] * (p["bought"] / p["sold"]) if partial else p["sold_usd"]
        held = max(p["bought"] - p["sold"], 0.0)
        price = prices.get(token)
        value = held * price if price is not None else None
        closed = p["sold"] >= p["bought"] * 0.9
        pnl = sold_usd + (value or 0) - p["bought_usd"] if (closed or value is not None) else None
        w = book.setdefault(wallet, {"wallet": wallet, "positions": [], "bought_usd": 0.0, "pnl_usd": 0.0, "closed": 0, "wins": 0,
                                     "partial": 0, "last_trade": None, "unpriced": 0})
        w["positions"].append({"token_address": token, "symbol": p["symbol"], "bought_usd": round(p["bought_usd"], 2), "sold_usd": round(sold_usd, 2),
                               "held_value_usd": round(value, 2) if value is not None else None, "pnl_usd": round(pnl, 2) if pnl is not None else None,
                               "closed": closed, "partial": partial, "trades": p["trades"]})
        w["bought_usd"] += p["bought_usd"]
        if pnl is None:
            w["unpriced"] += 1
        else:
            w["pnl_usd"] += pnl
        if closed:
            w["closed"] += 1
            w["wins"] += 1 if pnl is not None and pnl > 0 else 0
        w["partial"] += 1 if partial else 0
        w["last_trade"] = max(w["last_trade"], p["last"]) if w["last_trade"] else p["last"]
    for w in book.values():
        w["roi"] = w["pnl_usd"] / w["bought_usd"] if w["bought_usd"] else None
        w["win_rate"] = w["wins"] / w["closed"] if w["closed"] else None
        w["qualifies"] = (w["closed"] >= GOOD_MIN_CLOSED and (w["win_rate"] or 0) >= GOOD_MIN_WIN_RATE and w["pnl_usd"] > 0
                          and w["bought_usd"] >= GOOD_MIN_BOUGHT)
        w["positions"].sort(key=lambda x: -(x["bought_usd"] or 0))
    return book


async def _prices(session: AsyncSession) -> tuple[list[dict[str, Any]], dict[str, float]]:
    rows = await catalog_rows(session)
    return rows, {r["address"].lower(): r["price_usd"] for r in rows if r.get("price_usd")}


async def traders(session: AsyncSession, days: int = 7, limit: int = 100, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    _, prices = await _prices(session)
    book = await wallet_book(session, days, now, prices)
    rows = sorted((w for w in book.values() if w["bought_usd"] >= GOOD_MIN_BOUGHT / 5), key=lambda w: -(w["pnl_usd"] or 0))
    start = await session.scalar(select(func.min(ChainTrade.traded_at)).where(ChainTrade.chain == CHAIN))
    return {"days": days, "since": _aware(start).isoformat() if start else None, "wallets": len(book),
            "qualifying": sum(1 for w in book.values() if w["qualifies"]),
            "rule": f"qualifies with at least {GOOD_MIN_CLOSED} closed positions, win rate {int(GOOD_MIN_WIN_RATE * 100)}%+, positive profit and "
                    f"${GOOD_MIN_BOUGHT:,.0f}+ bought - on trades of ${MIN_TRADE_USD}+ we saw",
            "traders": [{**{k: v for k, v in w.items() if k != "positions"}, "top_positions": w["positions"][:5]} for w in rows[:limit]]}


async def tokens(session: AsyncSession, limit: int = 200, min_liquidity: float = 0, query: str | None = None,
                 now: datetime | None = None) -> dict[str, Any]:
    """The full Elysium list, each token with its on-chain summary, holder growth, and 24h wallet flow."""
    now = now or datetime.now(UTC)
    base = await chain_catalog.tokens(session, CHAIN, limit=1000, min_liquidity=min_liquidity, query=query)
    info, _ = await load_snapshot(session, INFO_KEY)
    info = info or {}
    flows = await _flows(session, now - timedelta(hours=24))
    then = await _holders_then(session, now - timedelta(hours=24))
    _, prices = await _prices(session)
    good = {w for w, v in (await wallet_book(session, 7, now, prices)).items() if v["qualifies"]}
    good_buyers: dict[str, set[str]] = defaultdict(set)
    if good:
        for token, wallet in (await session.execute(select(ChainTrade.token_address, ChainTrade.wallet).where(
                ChainTrade.chain == CHAIN, ChainTrade.side == "buy", ChainTrade.traded_at >= now - timedelta(hours=24),
                ChainTrade.wallet.in_(good)))).all():
            good_buyers[token].add(wallet)
    out = []
    for row in base["tokens"][:limit]:
        addr = row["address"].lower()
        meta = info.get(addr) or {}
        holders = meta.get("holders")
        first = then.get(addr)
        growth = holders - first[1] if holders is not None and first and first[0] < now - timedelta(hours=1) else None
        supply = meta.get("total_supply")
        cap = supply * row["price_usd"] if supply and row.get("price_usd") else None
        # GeckoTerminal's market cap first: Elyscan's total supply is only what exists ON Elysium, which for a bridged token (KNTQ)
        # is a small part of the real supply. supply x price is the fallback for tokens GeckoTerminal has no figure for.
        gecko_cap = row.get("market_cap_usd")
        out.append({**row, "name": meta.get("name"), "holders": holders, "holders_change_24h": growth,
                    "total_supply": supply, "market_cap_usd": gecko_cap or cap,
                    "market_cap_source": "GeckoTerminal" if gecko_cap else ("supply on Elysium x price (Elyscan)" if cap else None),
                    "flow_24h": flows.get(addr), "good_trader_buyers_24h": len(good_buyers.get(addr, ()))})
    state, _ = await load_snapshot(session, STATE_KEY)
    return {"chain": CHAIN, "updated_at": base.get("updated_at"), "total": base["total"], "tokens": out, "sources": state or {},
            "flow_note": f"wallet flow = trades of ${MIN_TRADE_USD}+ on the token's deepest pool, last 24h"}


async def token_detail(session: AsyncSession, address: str, now: datetime | None = None) -> dict[str, Any] | None:
    now = now or datetime.now(UTC)
    addr = address.lower()
    listing = await tokens(session, limit=1000, now=now)
    row = next((t for t in listing["tokens"] if t["address"].lower() == addr), None)
    trades = (await session.scalars(select(ChainTrade).where(ChainTrade.chain == CHAIN, ChainTrade.token_address == addr)
                                    .order_by(ChainTrade.traded_at.desc()).limit(400))).all()
    if row is None and not trades:
        return None
    since = now - timedelta(hours=24)
    _, prices = await _prices(session)
    book = await wallet_book(session, 7, now, prices)
    per_wallet: dict[str, dict[str, Any]] = defaultdict(lambda: {"buy_usd": 0.0, "sell_usd": 0.0, "trades": 0})
    hourly: dict[str, dict[str, float]] = defaultdict(lambda: {"buy_usd": 0.0, "sell_usd": 0.0})
    for t in trades:
        at = _aware(t.traded_at)
        if at < since:
            continue
        w = per_wallet[t.wallet]
        w["buy_usd" if t.side == "buy" else "sell_usd"] += float(t.amount_usd or 0)
        w["trades"] += 1
        hourly[at.strftime("%Y-%m-%dT%H:00Z")]["buy_usd" if t.side == "buy" else "sell_usd"] += float(t.amount_usd or 0)

    def wallet_row(wallet: str, v: dict[str, Any]) -> dict[str, Any]:
        b = book.get(wallet) or {}
        return {"wallet": wallet, **{k: round(x, 2) if isinstance(x, float) else x for k, x in v.items()}, "net_usd": round(v["buy_usd"] - v["sell_usd"], 2),
                "trader_pnl_usd": round(b["pnl_usd"], 2) if b else None, "trader_win_rate": b.get("win_rate"), "qualifies": bool(b.get("qualifies"))}

    ranked = sorted(per_wallet.items(), key=lambda kv: -(kv[1]["buy_usd"] - kv[1]["sell_usd"]))
    snaps = (await session.execute(select(TokenSnapshot.at, TokenSnapshot.holders, TokenSnapshot.price_usd).where(
        TokenSnapshot.chain == CHAIN, TokenSnapshot.token_address == addr, TokenSnapshot.source == "elyscan",
        TokenSnapshot.holders.is_not(None)).order_by(TokenSnapshot.at))).all()
    return {"token": row, "top_buyers_24h": [wallet_row(w, v) for w, v in ranked[:15] if v["buy_usd"] > v["sell_usd"]],
            "top_sellers_24h": [wallet_row(w, v) for w, v in reversed(ranked[-15:]) if v["sell_usd"] > v["buy_usd"]],
            "hourly_flow_24h": [{"hour": h, **{k: round(x, 2) for k, x in v.items()}} for h, v in sorted(hourly.items())],
            "holders_history": [{"at": _aware(a).isoformat(), "holders": h, "price_usd": float(p) if p is not None else None} for a, h, p in snaps[-200:]],
            "recent_trades": [{"at": _aware(t.traded_at).isoformat(), "wallet": t.wallet, "side": t.side, "amount_usd": float(t.amount_usd or 0),
                               "price_usd": float(t.price_usd) if t.price_usd is not None else None, "tx_hash": t.tx_hash} for t in trades[:60]],
            "note": listing["flow_note"]}


async def status(session: AsyncSession) -> dict[str, Any]:
    state, _ = await load_snapshot(session, STATE_KEY)
    count = await session.scalar(select(func.count()).select_from(ChainTrade).where(ChainTrade.chain == CHAIN))
    start = await session.scalar(select(func.min(ChainTrade.traded_at)).where(ChainTrade.chain == CHAIN))
    return {**(state or {}), "stored_trades": count or 0, "trades_since": _aware(start).isoformat() if start else None,
            "min_trade_usd": MIN_TRADE_USD}
