"""Smart-money tracking: which tokens do GMGN's smart wallets and KOLs buy?

Flow: ``gmgn-cli track smartmoney|kol`` rows -> normalized -> persisted
(deduplicated) -> aggregated per token over a sliding window -> signal strength.
The aggregation functions are pure so they can be tested without a database.
"""

from __future__ import annotations

import logging
import math
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import trade_quality
from app.config.settings import Settings, get_settings
from app.database.models import FeedSnapshot, SmartMoneyTrade
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services.alert_service import AlertService
from app.services.stocks import is_tokenized_stock, parse_symbols

STOCKS_KEY = "stock_addresses"
SECURITY_KEY = "security_cache"
BLOCKED_TTL_SECONDS = 6 * 3600  # a scam stays blocked for hours even if GMGN data flickers

LOGGER = logging.getLogger(__name__)

# GMGN lists both legs of a swap, so the quote leg (SOL, WETH, stablecoins...)
# shows up as a "token" that smart money "bought". Those are not signals.
IGNORED_SYMBOLS = {
    "SOL", "WSOL", "ETH", "WETH", "BNB", "WBNB", "USDC", "USDT", "DAI", "USD1",
    "BUSD", "FDUSD", "USDE", "PYUSD", "CBBTC", "WBTC", "BTCB",
}
IGNORED_ADDRESSES = {
    "so11111111111111111111111111111111111111112",
    "epjfwdd5aufqssqem2qn1xzybapc8g4weggkzwytdt1v",
    "es9vmfrzacermjfrf4h2fyd4kconky11mcce8benwnyb",
    "0x0000000000000000000000000000000000000000",
    "0x4200000000000000000000000000000000000006",
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
    "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "0xdac17f958d2ee523a2206206994597c13d831ec7",
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
    "0x55d398326f99059ff775485246999027b3197955",
    "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",
}

LEVELS = ("weak", "medium", "strong", "very_strong")


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_ignored_token(address: str | None, symbol: str | None) -> bool:
    if not address:
        return True
    if address.lower() in IGNORED_ADDRESSES:
        return True
    return bool(symbol) and symbol.upper() in IGNORED_SYMBOLS


def normalize_trade(chain: str, kind: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """One ``track smartmoney|kol`` row -> flat dict, or None if it is not usable."""
    address = row.get("base_address")
    token = row.get("base_token") if isinstance(row.get("base_token"), dict) else {}
    symbol = token.get("symbol")
    side = str(row.get("side") or "").lower()
    wallet = row.get("maker")
    timestamp = row.get("timestamp")
    if side not in {"buy", "sell"} or not wallet or not isinstance(timestamp, (int, float)):
        return None
    if is_ignored_token(address, symbol):
        return None
    info = row.get("maker_info") if isinstance(row.get("maker_info"), dict) else {}
    tx = str(row.get("transaction_hash") or "")
    return {
        "trade_key": f"{chain}:{tx}:{wallet}:{side}:{address}"[:400],
        "chain": chain,
        "source": kind,
        "wallet": str(wallet),
        "wallet_name": (info.get("name") or info.get("twitter_name") or info.get("twitter_username") or None),
        "wallet_tags": [str(tag) for tag in (info.get("tags") or [])],
        "side": side,
        "token_address": str(address),
        "token_symbol": str(symbol) if symbol else None,
        "launchpad": str(token.get("launchpad")) if token.get("launchpad") else None,
        "amount_usd": _to_float(row.get("amount_usd")),
        "price_usd": _to_float(row.get("price_usd")),
        "buy_cost_usd": _to_float(row.get("buy_cost_usd")),
        "is_open_or_close": row.get("is_open_or_close") if isinstance(row.get("is_open_or_close"), int) else None,
        "tx_hash": tx or None,
        "traded_at": datetime.fromtimestamp(float(timestamp), UTC),
    }


def trade_to_dict(trade: SmartMoneyTrade) -> dict[str, Any]:
    traded_at = trade.traded_at
    if traded_at.tzinfo is None:
        traded_at = traded_at.replace(tzinfo=UTC)
    return {
        "chain": trade.chain, "source": trade.source, "wallet": trade.wallet,
        "wallet_name": trade.wallet_name, "wallet_tags": trade.wallet_tags or [],
        "side": trade.side, "token_address": trade.token_address,
        "token_symbol": trade.token_symbol, "launchpad": trade.launchpad,
        "amount_usd": float(trade.amount_usd) if trade.amount_usd is not None else None,
        "price_usd": float(trade.price_usd) if trade.price_usd is not None else None,
        "buy_cost_usd": float(trade.buy_cost_usd) if trade.buy_cost_usd is not None else None,
        "is_open_or_close": trade.is_open_or_close, "tx_hash": trade.tx_hash,
        "traded_at": traded_at,
    }


def _is_kol(trade: dict[str, Any]) -> bool:
    tags = {str(tag).lower() for tag in trade.get("wallet_tags") or []}
    return trade.get("source") == "kol" or bool(tags & {"kol", "renowned"})


def signal_level(smart_buyers: int, kol_buyers: int, full_opens: int, exits: int, cluster_min: int) -> str:
    """Strength ladder from the gmgn-track playbook."""
    if smart_buyers >= cluster_min and kol_buyers >= 1 and full_opens >= 1 and exits == 0:
        return "very_strong"
    if smart_buyers >= cluster_min:
        return "strong"
    if smart_buyers >= 2 or (smart_buyers == 1 and full_opens >= 1):
        return "medium"
    return "weak"


def aggregate_tokens(
    trades: list[dict[str, Any]], now: datetime | None = None, min_trade_usd: float = 0,
    cluster_min: int = 3,
) -> list[dict[str, Any]]:
    """Group trades by (chain, token) and rate how strongly smart money is buying."""
    now = now or datetime.now(UTC)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for trade in trades:
        groups[(trade["chain"], trade["token_address"])].append(trade)

    rows: list[dict[str, Any]] = []
    for (chain, address), items in groups.items():
        buys = [t for t in items if t["side"] == "buy" and (t.get("amount_usd") or 0) >= min_trade_usd]
        sells = [t for t in items if t["side"] == "sell" and (t.get("amount_usd") or 0) >= min_trade_usd]
        if not buys:
            continue
        buyers = {t["wallet"] for t in buys}
        smart_buyers = {t["wallet"] for t in buys if not _is_kol(t)}
        kol_buyers = {t["wallet"] for t in buys if _is_kol(t)}
        sellers = {t["wallet"] for t in sells}
        exits = {t["wallet"] for t in sells if t.get("is_open_or_close") == 1}
        full_opens = {t["wallet"] for t in buys if t.get("is_open_or_close") == 0}
        buy_usd = sum(t.get("amount_usd") or 0 for t in buys)
        sell_usd = sum(t.get("amount_usd") or 0 for t in sells)
        first = min(t["traded_at"] for t in buys)
        last = max(t["traded_at"] for t in buys)
        weighted = [(t["price_usd"], t["amount_usd"]) for t in buys if t.get("price_usd") and t.get("amount_usd")]
        avg_price = (
            sum(p * a for p, a in weighted) / sum(a for _, a in weighted) if weighted else None
        )
        level = signal_level(len(smart_buyers), len(kol_buyers), len(full_opens), len(exits), cluster_min)
        minutes_since = max((now - last).total_seconds() / 60, 0)

        score = (
            min(len(buyers), 8) / 8 * 45
            + min(math.log10(1 + buy_usd) / 5, 1) * 25
            + (10 if kol_buyers else 0)
            + (10 if minutes_since <= 10 else 5 if minutes_since <= 30 else 0)
            + (10 if buy_usd > sell_usd else 0)
        )
        flags: list[str] = []
        if len(exits) >= max(len(buyers) // 2, 1) and exits:
            score -= 25
            flags.append("smart money exiting")
        if kol_buyers and not smart_buyers:
            flags.append("KOL only, no smart wallets")
        if len(buyers) == 1 and buy_usd < 1000:
            flags.append("single small buy")
        symbol = next((t["token_symbol"] for t in items if t.get("token_symbol")), None)
        launchpad = next((t["launchpad"] for t in items if t.get("launchpad")), None)
        rows.append({
            "chain": chain, "address": address, "symbol": symbol, "launchpad": launchpad,
            "buyers": len(buyers), "smart_buyers": len(smart_buyers), "kol_buyers": len(kol_buyers),
            "sellers": len(sellers), "exits": len(exits), "full_opens": len(full_opens),
            "buy_count": len(buys), "buy_usd": round(buy_usd, 2), "sell_usd": round(sell_usd, 2),
            "net_usd": round(buy_usd - sell_usd, 2), "avg_buy_price_usd": avg_price,
            "first_buy_at": first.isoformat(), "last_buy_at": last.isoformat(),
            "span_minutes": round((last - first).total_seconds() / 60, 1),
            "minutes_since_last_buy": round(minutes_since, 1),
            "level": level, "score": round(max(0.0, min(score, 100.0)), 1), "flags": flags,
        })
    rows.sort(key=lambda r: (LEVELS.index(r["level"]), r["score"]), reverse=True)
    return rows


def aggregate_wallets(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Most active smart wallets in the window."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for trade in trades:
        groups[(trade["chain"], trade["wallet"])].append(trade)
    rows = []
    for (chain, wallet), items in groups.items():
        buys = [t for t in items if t["side"] == "buy"]
        last = max(t["traded_at"] for t in items)
        rows.append({
            "chain": chain, "wallet": wallet,
            "name": next((t["wallet_name"] for t in items if t.get("wallet_name")), None),
            "tags": sorted({tag for t in items for tag in t.get("wallet_tags") or []}),
            "source": items[0]["source"],
            "trades": len(items), "buys": len(buys), "sells": len(items) - len(buys),
            "tokens": len({t["token_address"] for t in items}),
            "buy_usd": round(sum(t.get("amount_usd") or 0 for t in buys), 2),
            "last_trade_at": last.isoformat(),
        })
    rows.sort(key=lambda r: (r["buy_usd"], r["trades"]), reverse=True)
    return rows


async def ingest_trades(session: AsyncSession, trades: list[dict[str, Any]]) -> int:
    """Insert trades we have not seen yet. Returns how many were new."""
    unique: dict[str, dict[str, Any]] = {}
    for trade in trades:
        unique.setdefault(trade["trade_key"], trade)
    keys = list(unique)
    seen: set[str] = set()
    for start in range(0, len(keys), 200):
        chunk = keys[start:start + 200]
        result = await session.scalars(select(SmartMoneyTrade.trade_key).where(SmartMoneyTrade.trade_key.in_(chunk)))
        seen.update(result.all())
    added = 0
    for key, trade in unique.items():
        if key in seen:
            continue
        session.add(SmartMoneyTrade(**{
            **trade,
            "amount_usd": Decimal(str(trade["amount_usd"])) if trade["amount_usd"] is not None else None,
            "price_usd": Decimal(str(trade["price_usd"])) if trade["price_usd"] is not None else None,
            "buy_cost_usd": Decimal(str(trade["buy_cost_usd"])) if trade["buy_cost_usd"] is not None else None,
        }))
        added += 1
    await session.flush()
    return added


async def recent_trades(
    session: AsyncSession, window_minutes: int, chain: str | None = None, limit: int | None = None,
) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(minutes=window_minutes)
    settings = get_settings()
    known: set[str] = set()
    if settings.exclude_stocks:
        stored, _ = await load_snapshot(session, STOCKS_KEY)
        known = set(stored or [])
    extra = parse_symbols(settings.exclude_symbols)
    query = select(SmartMoneyTrade).where(SmartMoneyTrade.traded_at >= since)
    if chain:
        query = query.where(SmartMoneyTrade.chain == chain)
    query = query.order_by(SmartMoneyTrade.traded_at.desc())
    if limit:
        query = query.limit(limit)
    trades = [trade_to_dict(row) for row in (await session.scalars(query)).all()]
    if settings.safety_filter:
        blocked = await blocked_keys(session)
        if blocked:
            trades = [
                t for t in trades
                if f"{t['chain']}:{t['token_address'] if t['chain'] == 'sol' else t['token_address'].lower()}"
                not in blocked
            ]
    trades = trade_quality.real_only(trades)           # wash trades, round trips, bad prints and duplicates never reach the lists
    if settings.exclude_stocks or extra:
        trades = [
            t for t in trades
            if not is_tokenized_stock(
                t["chain"], t["token_symbol"], None, t["token_address"],
                known if settings.exclude_stocks else (), extra,
            )
        ]
    return trades


async def stock_predicate(session: AsyncSession, settings=None):
    """``hidden(chain, symbol, address) -> bool``: True for tokenized stocks and anything in EXCLUDE_SYMBOLS.

    The same rule the lists use (``recent_trades``), for code that reads the stored trades directly (signals, alert rules,
    lifecycle recording), so a stock can never produce a signal or an alert just because it skipped the list filter."""
    settings = settings or get_settings()
    known: set[str] = set()
    if settings.exclude_stocks:
        stored, _ = await load_snapshot(session, STOCKS_KEY)
        known = {str(a).lower() for a in (stored or [])}
    extra = parse_symbols(settings.exclude_symbols)
    active = settings.exclude_stocks or bool(extra)

    def hidden(chain: str | None, symbol: str | None, address: str | None) -> bool:
        return active and is_tokenized_stock(chain, symbol, None, address, known if settings.exclude_stocks else (), extra)

    return hidden


async def blocked_keys(session: AsyncSession) -> set[str]:
    """Cache keys ("chain:address") of tokens currently known to be unsafe."""
    stored, _ = await load_snapshot(session, SECURITY_KEY)
    now = time.time()
    return {
        k for k, v in (stored or {}).items()
        if v.get("status") == "blocked" and now - v.get("ts", 0) < BLOCKED_TTL_SECONDS
    }


async def save_snapshot(session: AsyncSession, key: str, payload: Any) -> None:
    row = await session.get(FeedSnapshot, key)
    now = datetime.now(UTC)
    if row is None:
        session.add(FeedSnapshot(key=key, payload=payload, updated_at=now))
    else:
        row.payload = payload
        row.updated_at = now
    # Commit now: a long-lived write transaction (held while waiting on GMGN / Telegram)
    # locks the SQLite file and made dashboard writes wait for many seconds.
    await session.commit()


async def load_snapshot(session: AsyncSession, key: str) -> tuple[Any, datetime | None]:
    row = await session.get(FeedSnapshot, key)
    if row is None:
        return None, None
    updated = row.updated_at
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    return row.payload, updated


def _note_supply(book: dict, chain: str, row: dict[str, Any]) -> None:
    """GMGN's trade rows carry the token's total supply: with the newest trade price that is the market cap, at no extra request."""
    token = row.get("base_token") if isinstance(row.get("base_token"), dict) else {}
    supply, price, ts = _to_float(token.get("total_supply")), _to_float(row.get("price_usd")), _to_float(row.get("timestamp"))
    if not supply or not price or ts is None:
        return
    key = (chain, str(row.get("base_address") or "").lower())
    if key not in book or ts > book[key][2]:
        book[key] = (supply, price, ts)


def _cluster_market(book: dict, row: dict[str, Any]) -> dict[str, Any]:
    seen = book.get((row["chain"], str(row["address"]).lower()))
    if seen:
        supply, price, _ = seen
        return {"price_usd": price, "market_cap_usd": round(supply * price, 2)}
    return {"price_usd": row["avg_buy_price_usd"]} if row.get("avg_buy_price_usd") else {}


async def refresh_smart_money(
    session: AsyncSession, settings: Settings, client: GmgnClient, alert_service: AlertService | None = None,
) -> dict[str, int]:
    """Pull smart-money + KOL trades for every chain, store them, raise cluster alerts."""
    fetched = added = alerts = errors = 0
    supply_price: dict[tuple[str, str], tuple[float, float, float]] = {}   # (chain, token) -> (total supply, latest price, its time)
    for chain in settings.gmgn_chain_list:
        batch: list[dict[str, Any]] = []
        for kind in ("smartmoney", "kol"):
            try:
                rows = await client.track_trades(kind, chain, settings.smart_money_trade_limit)
            except GmgnProviderError as exc:
                errors += 1
                LOGGER.warning("GMGN track %s/%s failed: %s", kind, chain, exc)
                continue
            fetched += len(rows)
            for row in rows:
                trade = normalize_trade(chain, kind, row)
                if trade:
                    batch.append(trade)
                    _note_supply(supply_price, chain, row)
        added += await ingest_trades(session, batch)
        await session.commit()

    if settings.smart_money_retention_hours > 0:  # 0 (default) keeps the full history
        cutoff = datetime.now(UTC) - timedelta(hours=settings.smart_money_retention_hours)
        await session.execute(delete(SmartMoneyTrade).where(SmartMoneyTrade.traded_at < cutoff))
        await session.commit()

    trades = await recent_trades(session, settings.smart_money_window_minutes)
    tokens = aggregate_tokens(
        trades, min_trade_usd=settings.smart_money_min_trade_usd,
        cluster_min=settings.smart_money_cluster_min_wallets,
    )
    await save_snapshot(session, "smart_money_tokens", tokens[:100])

    if alert_service is not None:
        from app.services.safety import SafetyChecker  # local import: safety imports this module

        checker = SafetyChecker(session, settings, client, lookups=8)
        await checker.load()
        for row in tokens:
            if row["level"] not in ("strong", "very_strong") or "smart money exiting" in row["flags"]:
                continue
            if settings.safety_filter:
                verdict = await checker.check({"chain": row["chain"], "address": row["address"]})
                if verdict.status != "ok":
                    continue  # never push an alert for a token that is unsafe or not yet verified
            event = {
                "type": "GMGN_SMART_MONEY",
                "chain": row["chain"], "address": row["address"], "symbol": row["symbol"],
                "text": (
                    f"Smart money cluster: {row['symbol'] or 'token'} ({row['chain']}) - "
                    f"{row['smart_buyers']} smart + {row['kol_buyers']} KOL wallets bought "
                    f"${row['buy_usd']:,.0f} in {row['span_minutes']:.0f} min [{row['level']}]"
                ),
                "usdValue": row["buy_usd"], "source": "gmgn",
                "details": {k: row.get(k) for k in ("smart_buyers", "kol_buyers", "buy_usd", "span_minutes", "level")},
                "market": _cluster_market(supply_price, row),
                "capturedAt": datetime.now(UTC).isoformat(),
            }
            created = await alert_service.create_provider_alert(
                session, event, event_id=f"sm:{row['chain']}:{row['address']}:{row['level']}",
            )
            if created:
                alerts += 1
    if alert_service is not None:
        await checker.save()
    return {"fetched": fetched, "new_trades": added, "tokens": len(tokens), "alerts": alerts, "errors": errors}


async def _hidden_clause(session: AsyncSession, settings: Settings):
    """SQL condition matching trades the lists hide (tokenized stocks, tokens that failed safety)."""
    from sqlalchemy import and_, case, func, or_

    from app.services.stocks import EQUITY_CHAINS, KNOWN_TICKERS

    parts = []
    if settings.exclude_stocks:
        stored, _ = await load_snapshot(session, STOCKS_KEY)
        known = {str(a).lower() for a in (stored or [])}
        if known:
            parts.append(func.lower(SmartMoneyTrade.token_address).in_(known))
        parts.append(and_(
            SmartMoneyTrade.chain.in_(EQUITY_CHAINS), func.upper(SmartMoneyTrade.token_symbol).in_(KNOWN_TICKERS),
        ))
    extra = parse_symbols(settings.exclude_symbols)
    if extra:
        from app.services.stocks import split_excludes

        symbols, pairs, addresses = split_excludes(extra)
        if symbols:
            parts.append(func.upper(SmartMoneyTrade.token_symbol).in_(symbols))
        for chain, symbol in pairs:
            parts.append(and_(SmartMoneyTrade.chain == chain, func.upper(SmartMoneyTrade.token_symbol) == symbol))
        if addresses:
            parts.append(func.lower(SmartMoneyTrade.token_address).in_(addresses))
    if settings.safety_filter:
        keys = sorted(await blocked_keys(session))
        # One "chain:address" key per row compared with IN lists. (A chain of hundreds of
        # OR/AND terms blew SQLite's expression-depth limit of 1000 on real data.)
        row_key = SmartMoneyTrade.chain.concat(":").concat(
            case((SmartMoneyTrade.chain == "sol", SmartMoneyTrade.token_address),
                 else_=func.lower(SmartMoneyTrade.token_address)))
        for start in range(0, len(keys), 400):
            parts.append(row_key.in_(keys[start:start + 400]))
    return or_(*parts) if parts else None


async def query_events(
    session: AsyncSession, *, chain: str | None = None, token: str | None = None, wallet: str | None = None,
    side: str | None = None, since: datetime | None = None, until: datetime | None = None,
    min_usd: float | None = None, include_hidden: bool = False, limit: int = 50, offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Stored smart-money / KOL trades, newest first, with the total for pagination."""
    from sqlalchemy import func, not_

    conditions = []
    if chain:
        conditions.append(SmartMoneyTrade.chain == chain)
    if token:
        conditions.append(func.lower(SmartMoneyTrade.token_address) == token.lower())
    if wallet:
        conditions.append(func.lower(SmartMoneyTrade.wallet) == wallet.lower())
    if side:
        conditions.append(SmartMoneyTrade.side == side)
    if since:
        conditions.append(SmartMoneyTrade.traded_at >= since)
    if until:
        conditions.append(SmartMoneyTrade.traded_at <= until)
    if min_usd is not None:
        conditions.append(SmartMoneyTrade.amount_usd >= min_usd)
    if not include_hidden:
        hidden = await _hidden_clause(session, get_settings())
        if hidden is not None:
            conditions.append(not_(hidden))
    total = await session.scalar(select(func.count()).select_from(SmartMoneyTrade).where(*conditions)) or 0
    rows = (await session.scalars(
        select(SmartMoneyTrade).where(*conditions)
        .order_by(SmartMoneyTrade.traded_at.desc(), SmartMoneyTrade.id.desc()).limit(limit).offset(offset)
    )).all()
    return [trade_to_dict(row) for row in rows], int(total)
