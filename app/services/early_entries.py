"""Early-entry / smart-exit detection on stored wallet and smart-money trades.

Pipeline (each step uses only data that existed at the time it is evaluated):

1. a wallet's FIRST buy of a token (smart-money feed or synced wallet activity) is a candidate;
2. the token's creation time comes from the provider (``token_meta``); no creation time -> never "early";
3. a buy within ``early_entry_window_hours`` of creation is stored as ``kind=entry`` (status ``pending``);
4. candles after the entry fill the 1h / 6h / 24h prices, the peak and the worst drop as horizons mature;
5. ``kind=exit`` rows do the same for a wallet's last sell of a fully exited token (did it sell before a drop?).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.early_entry import (
    HORIZONS,
    entry_score,
    evaluate_exit,
    evaluate_outcome,
    is_early,
    wallet_early_score,
)
from app.analyzers.wallet_pnl import build_ledger
from app.config.settings import Settings
from app.database.models import EarlyEntry, SmartMoneyTrade, TokenMeta, Wallet, WalletTrade
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services.charts import normalize_candles
from app.services.smart_money import load_snapshot, save_snapshot
from app.services.wallet_intel import _aware, _dec, trade_row_dict

LOGGER = logging.getLogger(__name__)
CURSOR_KEY = "early_entry_cursor"
MAX_NEW_PER_PASS = 200
GIVE_UP_AFTER = timedelta(days=3)  # an entry that still has no usable candles after this is closed as "nodata"
MIN_EXIT_USD = 100.0


def _ts(value: datetime) -> float:
    return _aware(value).timestamp()


def _is_rate_limit(exc: Exception) -> bool:
    return "rate limit" in str(exc).lower() or "queue is full" in str(exc).lower()


# ------------------------------------------------------------------ token meta

async def get_token_meta(session: AsyncSession, chain: str, address: str) -> TokenMeta | None:
    return await session.scalar(select(TokenMeta).where(TokenMeta.chain == chain, TokenMeta.address == address))


async def fetch_token_meta(session: AsyncSession, client: GmgnClient, chain: str, address: str,
                           symbol: str | None = None) -> TokenMeta:
    """Store the token's creation time (None when the provider does not know it - never guessed)."""
    info = await client.token_info(chain, address)
    created = None
    if isinstance(info, dict):
        stamp = info.get("creation_timestamp") or info.get("open_timestamp")
        created = datetime.fromtimestamp(float(stamp), UTC) if stamp else None
    meta = await get_token_meta(session, chain, address)
    now = datetime.now(UTC)
    if meta is None:
        meta = TokenMeta(chain=chain, address=address, first_seen_at=now)
        session.add(meta)
    meta.symbol = (info.get("symbol") if isinstance(info, dict) else None) or symbol or meta.symbol
    meta.name = (info.get("name") if isinstance(info, dict) else None) or meta.name
    meta.created_at = created or meta.created_at
    meta.updated_at = now
    await session.flush()
    return meta


# ------------------------------------------------------------------ candidates

async def first_buys(session: AsyncSession, keys: list[tuple[str, str, str]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Earliest known buy per (chain, wallet, token) across the smart-money feed and wallet activity."""
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    for start in range(0, len(keys), 150):
        chunk = keys[start:start + 150]
        for model, wallet_col in ((SmartMoneyTrade, SmartMoneyTrade.wallet), (WalletTrade, WalletTrade.wallet)):
            cond = or_(*[and_(model.chain == c, wallet_col == w, model.token_address == t) for c, w, t in chunk])
            rows = (await session.scalars(select(model).where(model.side == "buy", cond).order_by(model.traded_at))).all()
            for row in rows:
                key = (row.chain, row.wallet, row.token_address)
                price = row.price_usd
                usd = row.amount_usd if model is SmartMoneyTrade else row.usd_value
                at = _aware(row.traded_at)
                current = found.get(key)
                if current is None or at < current["at"]:
                    found[key] = {"at": at, "price": price, "usd": usd, "symbol": row.token_symbol}
    return found


async def discover_entries(session: AsyncSession, settings: Settings, client: GmgnClient, budget: int) -> dict[str, int]:
    """Find new early entries since the last scan. Returns counts and the requests used."""
    cursor, _ = await load_snapshot(session, CURSOR_KEY)
    since = datetime.fromisoformat(cursor["since"]) if isinstance(cursor, dict) and cursor.get("since") else \
        datetime.now(UTC) - timedelta(days=7)  # first run: bootstrap from the stored history
    rows: dict[tuple[str, str, str], datetime] = {}
    for model in (SmartMoneyTrade, WalletTrade):
        found = (await session.execute(
            select(model.chain, model.wallet, model.token_address, func.min(model.traded_at))
            .where(model.side == "buy", model.traded_at > since).group_by(model.chain, model.wallet, model.token_address)
            .limit(MAX_NEW_PER_PASS * 3)
        )).all()
        for chain, wallet, token, at in found:
            key = (chain, wallet, token)
            rows[key] = min(rows[key], _aware(at)) if key in rows else _aware(at)
    existing = set()
    if rows:
        keys = list(rows)
        for start in range(0, len(keys), 150):
            chunk = keys[start:start + 150]
            cond = or_(*[and_(EarlyEntry.chain == c, EarlyEntry.wallet == w, EarlyEntry.token_address == t) for c, w, t in chunk])
            existing.update((await session.execute(select(EarlyEntry.chain, EarlyEntry.wallet, EarlyEntry.token_address).where(
                EarlyEntry.kind == "entry", cond))).all())
    todo = [k for k in rows if k not in existing][:MAX_NEW_PER_PASS]
    firsts = await first_buys(session, todo)
    created = requests = skipped = 0
    window = settings.early_entry_window_hours * 3600
    newest = since
    unhandled: datetime | None = None  # earliest trade we could not process yet (budget / rate limit)
    for key in todo:
        chain, wallet, token = key
        first = firsts.get(key)
        if not first or first["price"] is None or float(first["price"]) <= 0:
            skipped += 1
            continue
        meta = await get_token_meta(session, chain, token)
        if meta is None:
            if requests >= budget or chain not in settings.gmgn_chain_list:
                unhandled = min(unhandled, first["at"]) if unhandled else first["at"]
                continue  # try again on a later pass (the cursor only moves past handled trades)
            try:
                meta = await fetch_token_meta(session, client, chain, token, first["symbol"])
                requests += 1
            except GmgnProviderError as exc:
                unhandled = min(unhandled, first["at"]) if unhandled else first["at"]
                if _is_rate_limit(exc):
                    break
                continue
        newest = max(newest, first["at"])
        if meta.created_at is None or not is_early(_ts(meta.created_at), first["at"].timestamp(), window):
            continue
        session.add(EarlyEntry(
            kind="entry", chain=chain, wallet=wallet, token_address=token, token_symbol=meta.symbol or first["symbol"],
            token_created_at=_aware(meta.created_at), event_at=first["at"],
            delay_seconds=int(first["at"].timestamp() - _ts(meta.created_at)), price_usd=_dec(first["price"]),
            usd_size=_dec(first["usd"]), status="pending",
        ))
        created += 1
    if not todo or len(todo) < MAX_NEW_PER_PASS:
        newest = max(newest, datetime.now(UTC) - timedelta(minutes=2))
    if unhandled is not None:  # never move the cursor past a trade that still has to be retried
        newest = min(newest, unhandled - timedelta(seconds=1))
    await save_snapshot(session, CURSOR_KEY, {"since": newest.isoformat()})
    await session.commit()
    return {"created": created, "requests": requests, "skipped": skipped}


async def discover_exits(session: AsyncSession, settings: Settings) -> int:
    """A fully exited position of a synced wallet becomes an exit row (to learn if it sold before a drop)."""
    created = 0
    since = datetime.now(UTC) - timedelta(days=7)
    wallets = (await session.scalars(select(Wallet).where(Wallet.last_activity_sync_at.is_not(None)))).all()
    for wallet in wallets:
        trades = (await session.scalars(select(WalletTrade).where(
            WalletTrade.chain == wallet.chain, WalletTrade.wallet == wallet.address
        ).order_by(WalletTrade.traded_at))).all()
        ledger = build_ledger([trade_row_dict(t) for t in trades])
        last_sell: dict[str, Any] = {}
        for event in ledger.realized:
            last_sell[event.token] = event
        for token, event in last_sell.items():
            open_qty = sum(lot.qty for lot in ledger.open_lots.get(token, ()))
            at = datetime.fromtimestamp(event.t, UTC)
            if open_qty > 1e-9 or at < since or event.proceeds < MIN_EXIT_USD or not event.sell_price:
                continue
            exists = await session.scalar(select(EarlyEntry.id).where(
                EarlyEntry.kind == "exit", EarlyEntry.chain == wallet.chain, EarlyEntry.wallet == wallet.address,
                EarlyEntry.token_address == token, EarlyEntry.event_at == at))
            if exists:
                continue
            session.add(EarlyEntry(
                kind="exit", chain=wallet.chain, wallet=wallet.address, token_address=token,
                token_symbol=event.symbol, event_at=at, price_usd=_dec(event.sell_price),
                usd_size=_dec(event.proceeds), status="pending",
            ))
            created += 1
    await session.commit()
    return created


# ------------------------------------------------------------------ evaluation

def _plan(first_event: datetime, now: datetime) -> tuple[str, int, int]:
    """(resolution name, seconds, window end) for the candles needed after an event."""
    horizon = min(now.timestamp(), first_event.timestamp() + HORIZONS["24h"])
    span = horizon - first_event.timestamp()
    name, seconds = ("5m", 300) if span <= 6 * 3600 else ("15m", 900)
    return name, seconds, int(horizon)


def apply_outcome(entry: EarlyEntry, outcome: dict[str, Any], now: datetime) -> None:
    for name in HORIZONS:
        value = outcome.get(f"price_{name}")
        setattr(entry, f"price_{name}", _dec(value) if value is not None else getattr(entry, f"price_{name}"))
    for key in ("max_price_after", "min_price_after"):
        if outcome.get(key) is not None:
            setattr(entry, key, _dec(outcome[key]))
    if outcome.get("evaluated_through"):
        entry.evaluated_through = datetime.fromtimestamp(outcome["evaluated_through"], UTC)
    entry.status = outcome["status"] if outcome["status"] != "pending" else entry.status
    entry.updated_at = now


async def evaluate_pending(session: AsyncSession, client: GmgnClient, settings: Settings, budget: int,
                           now: datetime | None = None) -> dict[str, int]:
    """Fill in what happened after each entry/exit, one candle request per token."""
    now = now or datetime.now(UTC)
    pending = (await session.scalars(select(EarlyEntry).where(EarlyEntry.status.in_(("pending", "partial")))
                                     .order_by(EarlyEntry.event_at))).all()
    by_token: dict[tuple[str, str], list[EarlyEntry]] = {}
    for entry in pending:
        if now - _aware(entry.event_at) > GIVE_UP_AFTER and entry.status == "pending":
            entry.status = "nodata"
            continue
        if _aware(entry.event_at) + timedelta(minutes=10) > now:
            continue  # nothing can have happened yet that is safe to judge
        by_token.setdefault((entry.chain, entry.token_address), []).append(entry)
    requests = updated = 0
    for (chain, token), entries in by_token.items():
        if requests >= budget:
            break
        if chain not in settings.gmgn_chain_list:
            continue
        first = min(_aware(e.event_at) for e in entries)
        name, seconds, until = _plan(first, now)
        try:
            rows = await client.market_kline(chain, token, name, since=int(first.timestamp()), until=until)
        except GmgnProviderError as exc:
            requests += 1
            if _is_rate_limit(exc):
                break
            continue
        requests += 1
        candles = normalize_candles(rows)
        for entry in entries:
            at = _aware(entry.event_at)
            price = float(entry.price_usd) if entry.price_usd else 0.0
            if entry.kind == "entry":
                outcome = evaluate_outcome(at.timestamp(), price, candles, now.timestamp(), seconds)
                apply_outcome(entry, outcome, now)
                score = entry_score(entry.delay_seconds or 0, price, outcome)
                entry.score = _dec(score) if score is not None else entry.score
            else:
                outcome = evaluate_exit(at.timestamp(), price, candles, now.timestamp(), seconds)
                apply_outcome(entry, outcome, now)
                entry.score = _dec(outcome["score"]) if outcome.get("score") is not None else entry.score
            updated += 1
    await session.commit()
    return {"requests": requests, "updated": updated}


async def run_pass(session: AsyncSession, settings: Settings, client: GmgnClient) -> dict[str, int]:
    """One worker pass: discover new entries/exits, then evaluate what has matured."""
    if not settings.wallet_intel_enabled:
        return {"created": 0, "updated": 0, "requests": 0}
    found = await discover_entries(session, settings, client, settings.early_entry_budget)
    exits = await discover_exits(session, settings)
    left = max(settings.early_entry_budget - found["requests"], 0)
    evaluated = await evaluate_pending(session, client, settings, left) if left else {"requests": 0, "updated": 0}
    return {"created": found["created"] + exits, "updated": evaluated["updated"],
            "requests": found["requests"] + evaluated["requests"]}


# ------------------------------------------------------------------ reading

def entry_dict(e: EarlyEntry) -> dict[str, Any]:
    price = float(e.price_usd) if e.price_usd else None

    def ret(value):
        return float(value) / price - 1 if value is not None and price else None

    out = {
        "kind": e.kind, "chain": e.chain, "wallet": e.wallet, "token_address": e.token_address,
        "token_symbol": e.token_symbol, "token_created_at": _aware(e.token_created_at), "event_at": _aware(e.event_at),
        "delay_seconds": e.delay_seconds, "price_usd": price, "usd_size": float(e.usd_size) if e.usd_size else None,
        "price_15m": float(e.price_15m) if e.price_15m is not None else None,
        "price_1h": float(e.price_1h) if e.price_1h is not None else None,
        "price_6h": float(e.price_6h) if e.price_6h is not None else None,
        "price_24h": float(e.price_24h) if e.price_24h is not None else None,
        "max_price_after": float(e.max_price_after) if e.max_price_after is not None else None,
        "min_price_after": float(e.min_price_after) if e.min_price_after is not None else None,
        "return_15m": ret(e.price_15m), "return_1h": ret(e.price_1h), "return_6h": ret(e.price_6h), "return_24h": ret(e.price_24h),
        "max_gain_after": ret(e.max_price_after), "max_drawdown_after": ret(e.min_price_after),
        "status": e.status, "score": float(e.score) if e.score is not None else None,
        "evaluated_through": _aware(e.evaluated_through),
    }
    if e.kind == "exit":
        drop, rise = out["max_drawdown_after"], out["max_gain_after"]
        out["label"] = ("unknown" if drop is None else "exited_before_dump" if drop <= -0.30
                        else "exited_early_missed_gain" if (rise or 0) >= 0.50 else "neutral")
    return out


async def wallet_entry_summary(session: AsyncSession, chain: str, wallet: str, as_of: datetime | None = None) -> dict[str, Any]:
    rows = (await session.scalars(select(EarlyEntry).where(
        EarlyEntry.kind == "entry", EarlyEntry.chain == chain, EarlyEntry.wallet == wallet))).all()
    items = [{"score": float(e.score) if e.score is not None else None, "event_at": _aware(e.event_at).timestamp(),
              "delay_seconds": e.delay_seconds, "price_usd": float(e.price_usd) if e.price_usd else 0.0,
              "price_1h": float(e.price_1h) if e.price_1h is not None else None,
              "price_6h": float(e.price_6h) if e.price_6h is not None else None,
              "price_24h": float(e.price_24h) if e.price_24h is not None else None,
              "max_price_after": float(e.max_price_after) if e.max_price_after is not None else None} for e in rows]
    summary = wallet_early_score(items, as_of=as_of.timestamp() if as_of else None)
    exits = (await session.scalars(select(EarlyEntry).where(
        EarlyEntry.kind == "exit", EarlyEntry.chain == chain, EarlyEntry.wallet == wallet))).all()
    labels = [entry_dict(x).get("label") for x in exits]
    summary.update({
        "entries_total": len(items), "entries_pending": sum(1 for e in rows if e.status in ("pending", "partial")),
        "exits_total": len(exits), "exits_before_dump": labels.count("exited_before_dump"),
    })
    return summary

