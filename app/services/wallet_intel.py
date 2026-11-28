"""Wallet Intelligence: registry, provider sync, stored history and computed performance.

Data flow (all real provider data, nothing invented):

* wallets are discovered from the smart-money feed or tracked by the user  -> ``wallets``
* ``portfolio profits`` / ``portfolio stats`` (provider-reported PnL)       -> ``wallet_snapshots`` (time series)
* ``portfolio activity`` (every buy/sell with price, USD value, fees)       -> ``wallet_trades`` (permanent)
* ``portfolio holdings`` (open positions, current valuation)                -> ``wallet_positions``
* the stored trades are replayed by ``analyze_wallet`` (FIFO, partial sells, fees) -> ``wallet_performance``

GMGN is rate limited, so ``WalletSync.run_pass`` spends a small request budget per pass on whatever is
most overdue (tracked wallets first, then the busiest smart wallets, then everyone else in batches).
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.wallet_pnl import analyze_wallet
from app.config.settings import Settings
from app.database.models import (
    SmartMoneyTrade,
    Wallet,
    WalletPerformance,
    WalletPosition,
    WalletSnapshot,
    WalletTrade,
)
from app.providers.gmgn import GmgnClient, GmgnProviderError

LOGGER = logging.getLogger(__name__)

PERIODS_PROFITS = ("1d", "7d", "30d", "all")
PERIODS_STATS = ("7d", "30d")
PROFITS_BATCH = 100
REGISTRY_KEY = "wallet_registry_cursor"


# ------------------------------------------------------------------ small helpers

def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _utc(ts: int | float | None) -> datetime | None:
    return datetime.fromtimestamp(ts, UTC) if ts else None


def _aware(value: datetime | None) -> datetime | None:
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


def norm_address(chain: str, address: str) -> str:
    """Solana addresses are case sensitive; EVM addresses are stored lower-case."""
    address = address.strip()
    return address if chain == "sol" else address.lower()


def activity_to_trade(chain: str, wallet: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """One ``portfolio activity`` row -> a ``wallet_trades`` dict (None when it cannot be used)."""
    kind = str(row.get("event_type") or "").lower().replace("_", "")
    side = {"buy": "buy", "sell": "sell", "transferin": "transfer_in", "transferout": "transfer_out"}.get(kind)
    token = row.get("token") if isinstance(row.get("token"), dict) else {}
    address = token.get("address") or row.get("token_address")
    timestamp = row.get("timestamp")
    if not side or not address or not isinstance(timestamp, (int, float)):
        return None
    fee = (_dec(row.get("gas_usd")) or Decimal(0)) + (_dec(row.get("dex_usd")) or Decimal(0))
    amount = _dec(row.get("token_amount"))
    counterparty = None
    if side == "transfer_in":
        counterparty = row.get("from_address") or None
    elif side == "transfer_out":
        counterparty = row.get("to_address") or None
    tx = str(row.get("tx_hash") or "")
    return {
        "trade_key": f"{chain}:{tx}:{wallet}:{side}:{address}:{amount}"[:500],
        "chain": chain, "wallet": wallet, "token_address": str(address),
        "token_symbol": str(token.get("symbol")) if token.get("symbol") else None,
        "side": side, "token_amount": amount, "price_usd": _dec(row.get("price_usd")),
        "usd_value": _dec(row.get("cost_usd")), "fee_usd": fee, "counterparty": counterparty,
        "tx_hash": tx or None, "launchpad": str(row.get("launchpad") or "") or None,
        "source": "gmgn_activity", "traded_at": datetime.fromtimestamp(float(timestamp), UTC),
    }


def trade_row_dict(trade: WalletTrade) -> dict[str, Any]:
    return {
        "chain": trade.chain, "wallet": trade.wallet, "token_address": trade.token_address,
        "token_symbol": trade.token_symbol, "side": trade.side,
        "token_amount": float(trade.token_amount) if trade.token_amount is not None else None,
        "price_usd": float(trade.price_usd) if trade.price_usd is not None else None,
        "usd_value": float(trade.usd_value) if trade.usd_value is not None else None,
        "fee_usd": float(trade.fee_usd) if trade.fee_usd is not None else None,
        "counterparty": trade.counterparty, "tx_hash": trade.tx_hash, "launchpad": trade.launchpad,
        "traded_at": _aware(trade.traded_at),
    }


# ------------------------------------------------------------------ registry

async def register_from_smart_money(session: AsyncSession) -> int:
    """Create wallet rows for smart-money / KOL wallets we have seen trading (incremental)."""
    from app.services.smart_money import load_snapshot, save_snapshot

    cursor, _ = await load_snapshot(session, REGISTRY_KEY)
    since = datetime.fromisoformat(cursor["since"]) if isinstance(cursor, dict) and cursor.get("since") else None
    query = (
        select(SmartMoneyTrade.chain, SmartMoneyTrade.wallet, SmartMoneyTrade.source,
               func.max(SmartMoneyTrade.traded_at), func.max(SmartMoneyTrade.wallet_name))
        .group_by(SmartMoneyTrade.chain, SmartMoneyTrade.wallet, SmartMoneyTrade.source)
    )
    if since:
        query = query.where(SmartMoneyTrade.traded_at >= since)
    rows = (await session.execute(query)).all()
    existing = {(w.chain, w.address): w for w in (await session.scalars(select(Wallet))).all()}
    created, newest = 0, since
    for chain, address, source, last_trade, name in rows:
        key = (chain, norm_address(chain, address))
        wallet = existing.get(key)
        last = _aware(last_trade)
        newest = last if newest is None or (last and last > _aware(newest)) else newest
        if wallet is None:
            wallet = Wallet(chain=chain, address=key[1], name=name or None, source=source,
                            first_seen_at=datetime.now(UTC), last_seen_at=last, last_trade_at=last)
            session.add(wallet)
            existing[key] = wallet
            created += 1
        else:
            if last and (wallet.last_trade_at is None or last > _aware(wallet.last_trade_at)):
                wallet.last_trade_at = wallet.last_seen_at = last
            if name and not wallet.name:
                wallet.name = name
    if newest:
        # step back a minute so rows written at the boundary are not skipped next time
        await save_snapshot(session, REGISTRY_KEY, {"since": (_aware(newest) - timedelta(minutes=1)).isoformat()})
    await session.commit()
    return created


async def get_wallet(session: AsyncSession, chain: str, address: str) -> Wallet | None:
    return await session.scalar(select(Wallet).where(Wallet.chain == chain, Wallet.address == norm_address(chain, address)))


class AmbiguousWallet(ValueError):
    """The same address exists on several chains (EVM): the caller must say which one."""


async def resolve_wallet_chain(session: AsyncSession, address: str, chain: str | None) -> str:
    if chain:
        return chain
    found = (await session.scalars(select(Wallet.chain).where(
        func.lower(Wallet.address) == address.strip().lower()))).all()
    chains = sorted(set(found))
    if len(chains) == 1:
        return chains[0]
    if not chains:
        raise LookupError("unknown wallet: pass ?chain=<chain>")
    raise AmbiguousWallet(f"this address is known on several chains ({', '.join(chains)}): pass ?chain=")


async def set_tracked(session: AsyncSession, chain: str, address: str, tracked: bool = True) -> Wallet:
    wallet = await get_wallet(session, chain, address)
    if wallet is None:
        wallet = Wallet(chain=chain, address=norm_address(chain, address), source="tracked",
                        first_seen_at=datetime.now(UTC), last_seen_at=datetime.now(UTC))
        session.add(wallet)
    wallet.tracked = tracked
    await session.commit()
    return wallet


# ------------------------------------------------------------------ provider sync

async def sync_profits(session: AsyncSession, client: GmgnClient, chain: str, wallets: list[Wallet],
                       periods: tuple[str, ...] = PERIODS_PROFITS) -> int:
    """Provider-reported PnL for a batch of wallets (one request per period). Returns requests used."""
    requests = 0
    now = datetime.now(UTC)
    by_address = {w.address: w for w in wallets}
    for period in periods:
        rows = await client.portfolio_profits(chain, [w.address for w in wallets], period)
        requests += 1
        for row in rows:
            address = norm_address(chain, str(row.get("wallet_address") or ""))
            if address not in by_address:
                continue
            session.add(WalletSnapshot(
                chain=chain, wallet=address, captured_at=now, period=period, source="gmgn_profits",
                realized_profit_usd=_dec(row.get("realized_profit")), realized_cost_usd=_dec(row.get("realized_profit_cost")),
                unrealized_profit_usd=_dec(row.get("unrealized_profit")), total_profit_usd=_dec(row.get("total_profit")),
                total_cost_usd=_dec(row.get("total_cost")), buys=row.get("buy"), sells=row.get("sell"),
            ))
    for wallet in wallets:
        wallet.last_profits_sync_at = now
    await session.commit()
    return requests


async def sync_stats(session: AsyncSession, client: GmgnClient, wallet: Wallet,
                     periods: tuple[str, ...] = PERIODS_STATS) -> int:
    requests = 0
    now = datetime.now(UTC)
    for period in periods:
        data = await client.portfolio_stats_one(wallet.chain, wallet.address, period)
        requests += 1
        if not data:
            continue
        stat = data.get("pnl_stat") if isinstance(data.get("pnl_stat"), dict) else {}
        common = data.get("common") if isinstance(data.get("common"), dict) else {}
        session.add(WalletSnapshot(
            chain=wallet.chain, wallet=wallet.address, captured_at=now, period=period, source="gmgn_stats",
            realized_profit_usd=_dec(data.get("realized_profit")), total_cost_usd=_dec(data.get("total_cost")),
            buys=data.get("buy"), sells=data.get("sell"), win_rate=_dec(stat.get("winrate")),
            token_count=stat.get("token_num"),
            avg_holding_seconds=int(stat["avg_holding_period"]) if stat.get("avg_holding_period") is not None else None,
            raw={"pnl_stat": stat, "bought_cost": data.get("bought_cost"), "sold_income": data.get("sold_income"),
                 "bought_fee": data.get("bought_fee"), "sold_fee": data.get("sold_fee")},
        ))
        if common.get("fund_from") and not wallet.funded_by:
            wallet.funded_by = str(common["fund_from"])
        if common.get("created_at") and not wallet.created_on_chain_at:
            wallet.created_on_chain_at = _utc(common["created_at"])
        if common.get("name") and not wallet.name:
            wallet.name = str(common["name"])
        if data.get("last_timestamp"):
            wallet.last_trade_at = _utc(data["last_timestamp"])
    wallet.last_stats_sync_at = now
    await session.commit()
    return requests


async def insert_trades(session: AsyncSession, trades: list[dict[str, Any]]) -> int:
    """Insert trades not stored yet (dedupe by trade_key). Returns how many were new."""
    unique = {t["trade_key"]: t for t in trades}
    seen: set[str] = set()
    keys = list(unique)
    for start in range(0, len(keys), 200):
        chunk = keys[start:start + 200]
        seen.update((await session.scalars(select(WalletTrade.trade_key).where(WalletTrade.trade_key.in_(chunk)))).all())
    added = 0
    for key, trade in unique.items():
        if key not in seen:
            session.add(WalletTrade(**trade))
            added += 1
    await session.flush()
    return added


async def sync_activity(session: AsyncSession, client: GmgnClient, wallet: Wallet, budget: int) -> dict[str, int]:
    """Pull wallet activity: new trades first, then backfill older pages while budget remains."""
    used = new_trades = 0
    first_time = wallet.history_newest_ts is None

    async def fetch(cursor: str | None):
        nonlocal used, new_trades
        rows, nxt = await client.portfolio_activity_page(wallet.chain, wallet.address, cursor)
        used += 1
        trades = [t for t in (activity_to_trade(wallet.chain, wallet.address, r) for r in rows) if t]
        added = await insert_trades(session, trades)
        new_trades += added
        stamps = [int(t["traded_at"].timestamp()) for t in trades]
        if stamps:
            wallet.history_newest_ts = max(stamps + ([wallet.history_newest_ts] if wallet.history_newest_ts else []))
            wallet.history_oldest_ts = min(stamps + ([wallet.history_oldest_ts] if wallet.history_oldest_ts else []))
        return rows, nxt, added, len(trades)

    cursor: str | None = None
    # 1) newest first; a page with already-known rows means we have caught up
    while used < budget:
        rows, nxt, added, seen = await fetch(cursor)
        if first_time:
            wallet.activity_cursor = nxt
            wallet.history_complete = nxt is None
        if not rows or nxt is None or (added < seen and not first_time):
            break
        cursor = nxt
    # 2) backfill older history from the stored cursor
    if not first_time and not wallet.history_complete and wallet.activity_cursor:
        cursor = wallet.activity_cursor
        while used < budget and cursor:
            rows, nxt, _added, _seen = await fetch(cursor)
            wallet.activity_cursor = nxt
            if not rows or nxt is None:
                wallet.history_complete = True
                break
            cursor = nxt
    wallet.last_activity_sync_at = datetime.now(UTC)
    await session.commit()
    return {"requests": used, "new_trades": new_trades}


async def sync_holdings(session: AsyncSession, client: GmgnClient, wallet: Wallet, max_pages: int = 2) -> int:
    used, cursor, rows_all = 0, None, []
    while used < max_pages:
        rows, cursor = await client.portfolio_holdings_page(wallet.chain, wallet.address, cursor)
        used += 1
        rows_all.extend(rows)
        if not cursor or not rows:
            break
    now = datetime.now(UTC)
    existing = {p.token_address: p for p in (await session.scalars(select(WalletPosition).where(
        WalletPosition.chain == wallet.chain, WalletPosition.wallet == wallet.address))).all()}
    for row in rows_all:
        token = row.get("token") if isinstance(row.get("token"), dict) else {}
        address = token.get("address") or row.get("token_address") or row.get("address")
        if not address:
            continue
        values = {
            "token_symbol": token.get("symbol") or row.get("symbol"), "balance": _dec(row.get("balance")),
            "usd_value": _dec(row.get("usd_value")), "bought_cost_usd": _dec(row.get("history_bought_cost")),
            "sold_income_usd": _dec(row.get("history_sold_income")), "realized_profit_usd": _dec(row.get("realized_profit")),
            "unrealized_profit_usd": _dec(row.get("unrealized_profit")), "total_profit_usd": _dec(row.get("total_profit")),
            "buys": row.get("history_total_buys"), "sells": row.get("history_total_sells"),
            "start_holding_at": _utc(row.get("start_holding_at")), "end_holding_at": _utc(row.get("end_holding_at")),
            "updated_at": now,
        }
        position = existing.get(str(address))
        if position is None:
            session.add(WalletPosition(chain=wallet.chain, wallet=wallet.address, token_address=str(address), **values))
        else:
            for key, value in values.items():
                setattr(position, key, value)
    wallet.last_holdings_sync_at = now
    await session.commit()
    return used


# ------------------------------------------------------------------ computed performance

async def wallet_prices(session: AsyncSession, chain: str, address: str) -> dict[str, float]:
    """Current USD price per token implied by the latest provider holdings snapshot."""
    prices: dict[str, float] = {}
    for p in (await session.scalars(select(WalletPosition).where(
            WalletPosition.chain == chain, WalletPosition.wallet == address))).all():
        if p.balance and p.usd_value and p.balance > 0:
            prices[p.token_address] = float(p.usd_value / p.balance)
    return prices


async def compute_performance(session: AsyncSession, wallet: Wallet, now: datetime | None = None,
                              persist: bool = True) -> dict[str, Any]:
    """Replay the stored trades. Stores one row per window per day (the metrics' own history)."""
    now = now or datetime.now(UTC)
    trades = (await session.scalars(select(WalletTrade).where(
        WalletTrade.chain == wallet.chain, WalletTrade.wallet == wallet.address
    ).order_by(WalletTrade.traded_at))).all()
    report = analyze_wallet(
        [trade_row_dict(t) for t in trades], now=now, prices=await wallet_prices(session, wallet.chain, wallet.address),
        history_complete=bool(wallet.history_complete),
    )
    report["coverage"]["history_oldest_ts"] = wallet.history_oldest_ts
    report["coverage"]["history_newest_ts"] = wallet.history_newest_ts
    report["coverage"]["last_activity_sync_at"] = wallet.last_activity_sync_at
    if persist:
        today = now.strftime("%Y-%m-%d")
        for name, metrics in report["windows"].items():
            row = await session.scalar(select(WalletPerformance).where(
                WalletPerformance.chain == wallet.chain, WalletPerformance.wallet == wallet.address,
                WalletPerformance.window == name, WalletPerformance.computed_on == today))
            payload = _json_safe({k: v for k, v in metrics.items() if k not in {"warnings"}})
            coverage = _json_safe(report["coverage"])
            if row is None:
                session.add(WalletPerformance(
                    chain=wallet.chain, wallet=wallet.address, window=name, computed_on=today, computed_at=now,
                    reliability=metrics["reliability"], metrics=payload, coverage=coverage))
            else:
                row.computed_at, row.reliability = now, metrics["reliability"]
                row.metrics, row.coverage = payload, coverage
        await session.commit()
    return report


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


async def provider_snapshots(session: AsyncSession, chain: str, address: str) -> dict[str, Any]:
    """Latest provider-reported numbers per period, plus when they were captured."""
    out: dict[str, Any] = {}
    for source in ("gmgn_profits", "gmgn_stats"):
        for period in PERIODS_PROFITS:
            row = await session.scalar(select(WalletSnapshot).where(
                WalletSnapshot.chain == chain, WalletSnapshot.wallet == address,
                WalletSnapshot.period == period, WalletSnapshot.source == source,
            ).order_by(WalletSnapshot.captured_at.desc()).limit(1))
            if row is None:
                continue
            cost = row.realized_cost_usd if source == "gmgn_profits" else row.total_cost_usd
            realized = row.realized_profit_usd
            out.setdefault(period, {})[source] = {
                "captured_at": _aware(row.captured_at), "realized_profit_usd": realized,
                "realized_cost_usd": row.realized_cost_usd, "unrealized_profit_usd": row.unrealized_profit_usd,
                "total_profit_usd": row.total_profit_usd, "total_cost_usd": row.total_cost_usd,
                "roi": float(realized / cost) if realized is not None and cost else None,
                "buys": row.buys, "sells": row.sells, "win_rate": row.win_rate, "token_count": row.token_count,
                "avg_holding_seconds": row.avg_holding_seconds,
            }
    return _json_safe(out)


def wallet_dict(w: Wallet) -> dict[str, Any]:
    return {
        "chain": w.chain, "address": w.address, "name": w.name, "tags": w.tags or [], "source": w.source,
        "tracked": bool(w.tracked), "first_seen_at": _aware(w.first_seen_at), "last_trade_at": _aware(w.last_trade_at),
        "funded_by": w.funded_by, "created_on_chain_at": _aware(w.created_on_chain_at),
        "sync": {
            "profits_at": _aware(w.last_profits_sync_at), "stats_at": _aware(w.last_stats_sync_at),
            "activity_at": _aware(w.last_activity_sync_at), "holdings_at": _aware(w.last_holdings_sync_at),
            "history_complete": bool(w.history_complete),
            "history_from": _utc(w.history_oldest_ts), "history_to": _utc(w.history_newest_ts),
        },
    }


# ------------------------------------------------------------------ scheduler

class WalletSync:
    """Spends a few GMGN requests per worker pass on whatever is most overdue."""

    def __init__(self) -> None:
        self.last_registry = 0.0
        self.errors = 0
        self.passes = 0

    async def run_pass(self, session: AsyncSession, settings: Settings, client: GmgnClient) -> dict[str, int]:
        if not settings.wallet_intel_enabled:
            return {"requests": 0, "wallets": 0, "trades": 0}
        if time.monotonic() - self.last_registry > 60:
            await register_from_smart_money(session)
            self.last_registry = time.monotonic()
        now = datetime.now(UTC)
        budget = settings.wallet_sync_budget
        used = trades = touched = 0
        gmgn_chains = set(settings.gmgn_chain_list)
        wallets = [w for w in (await session.scalars(select(Wallet))).all() if w.chain in gmgn_chains]
        if not wallets:
            return {"requests": 0, "wallets": 0, "trades": 0}

        def age(ts: datetime | None) -> float:
            return (now - _aware(ts)).total_seconds() if ts else float("inf")

        tracked = [w for w in wallets if w.tracked]
        recent = datetime.now(UTC) - timedelta(hours=24)
        busy = (await session.execute(
            select(SmartMoneyTrade.chain, SmartMoneyTrade.wallet, func.count().label("n"))
            .where(SmartMoneyTrade.traded_at >= recent).group_by(SmartMoneyTrade.chain, SmartMoneyTrade.wallet)
            .order_by(func.count().desc()).limit(settings.wallet_top_active)
        )).all()
        busy_keys = {(c, norm_address(c, a)) for c, a, _ in busy}
        top = [w for w in wallets if (w.chain, w.address) in busy_keys and not w.tracked]
        deep = tracked + top  # wallets that get activity, stats and holdings
        profit_every = settings.wallet_profits_interval_hours * 3600

        async def activity_step() -> None:
            nonlocal used, trades, touched
            # most overdue deep wallets first (tracked wallets every 5 min, busy ones every 30 min)
            for wallet in sorted(deep, key=lambda w: -age(w.last_activity_sync_at)):
                limit = 300 if wallet.tracked else 1800
                if used >= budget or age(wallet.last_activity_sync_at) < limit:
                    continue
                result = await sync_activity(session, client, wallet, min(settings.wallet_activity_pages, budget - used))
                used += result["requests"]
                trades += result["new_trades"]
                touched += 1

        async def profits_step() -> None:
            nonlocal used, touched
            # provider PnL in batches of 100 (deep wallets every few hours, the rest daily)
            for chain in sorted(gmgn_chains):
                due = [w for w in wallets if w.chain == chain and age(w.last_profits_sync_at) >= (
                    profit_every if w in deep else settings.wallet_registry_profits_hours * 3600)]
                if due and used + len(PERIODS_PROFITS) <= budget:
                    due.sort(key=lambda w: -age(w.last_profits_sync_at))
                    used += await sync_profits(session, client, chain, due[:PROFITS_BATCH])
                    touched += min(len(due), PROFITS_BATCH)

        self.passes += 1
        try:
            # activity and provider PnL take turns being first, so neither starves the other
            for step in ((activity_step, profits_step) if self.passes % 2 else (profits_step, activity_step)):
                await step()
            # 3) stats (win rate, holding time) and holdings (open positions) for deep wallets
            for wallet in sorted(deep, key=lambda w: -age(w.last_stats_sync_at)):
                if used + len(PERIODS_STATS) <= budget and age(wallet.last_stats_sync_at) >= profit_every:
                    used += await sync_stats(session, client, wallet)
            for wallet in sorted(tracked, key=lambda w: -age(w.last_holdings_sync_at)):
                if used + 2 <= budget and age(wallet.last_holdings_sync_at) >= 1800:
                    used += await sync_holdings(session, client, wallet)
        except GmgnProviderError as exc:
            self.errors += 1
            LOGGER.warning("wallet sync paused: %s", exc)
            await session.rollback()
        return {"requests": used, "wallets": touched, "trades": trades}
