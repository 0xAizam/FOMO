"""Hot-token discovery: merge every trending signal into one ranked list.

Sources (each optional - a failing source is skipped, never fatal):

* GMGN trending (5m and 1h), hot searches, trenches (new / near graduation)
* Smart-money buys stored by ``smart_money.refresh_smart_money``
* GeckoTerminal trending pools and DexScreener boosts (keyless, cross-check)

``score_candidate`` is pure: it turns a merged candidate into a 0-100 heat
score plus human-readable reasons and risk flags.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.providers.public_markets import PublicMarkets
from app.services.alert_service import AlertService
from app.services.gmgn_market import _token_row
from app.services.safety import SafetyChecker
from app.services.smart_money import (
    STOCKS_KEY,
    aggregate_tokens,
    is_ignored_token,
    load_snapshot,
    recent_trades,
    save_snapshot,
)
from app.services.stocks import (
    KNOWN_TICKERS,
    is_tokenized_stock,
    learn_stock_addresses,
    name_is_stock,
    parse_symbols,
)
from app.telegram.formatter import market_of

LOGGER = logging.getLogger(__name__)

CHAIN_EMOJI = {"sol": "◎", "bsc": "◆", "base": "▲", "eth": "Ξ", "robinhood": "🪶", "elysium": "✦"}
# independent signal groups: agreement between groups is worth more than one loud source
GROUPS = ("gmgn_trending", "hot_search", "smart_money", "gecko_trending", "dex_boost", "launchpad")


def _key(chain: str, address: str) -> tuple[str, str]:
    return chain, address if chain == "sol" else address.lower()


def _rank_points(rank: int, size: int, maximum: float) -> float:
    if size <= 0:
        return 0.0
    return maximum * max(0.0, 1 - (rank - 1) / size)


def merge_candidate(pool: dict[tuple[str, str], dict[str, Any]], row: dict[str, Any], source: str,
                    rank: int | None = None, size: int | None = None) -> None:
    """Add one normalized token row to the candidate pool under `source`."""
    chain, address = row.get("chain"), row.get("address")
    if not chain or not address or is_ignored_token(address, row.get("symbol")):
        return
    candidate = pool.setdefault(_key(chain, address), {
        "chain": chain, "address": address, "symbol": None, "sources": {},
    })
    candidate["sources"][source] = {"rank": rank, "size": size}
    for field, value in row.items():
        if field in {"chain", "address"} or value is None:
            continue
        # first source wins for identity fields, GMGN rows are merged first so
        # their risk data is preferred; later sources only fill gaps.
        if candidate.get(field) is None:
            candidate[field] = value


def score_candidate(candidate: dict[str, Any], min_liquidity: float = 5000) -> dict[str, Any]:
    """Heat score (0-100), reasons and risk flags for one merged candidate."""
    sources: dict[str, dict[str, Any]] = candidate.get("sources", {})
    reasons: list[str] = []
    flags: list[str] = []
    score = 0.0

    def info(name: str) -> dict[str, Any] | None:
        return sources.get(name)

    for name, label, maximum in (
        ("gmgn_trending_5m", "GMGN trending 5m", 20), ("gmgn_trending_1h", "GMGN trending 1h", 15),
    ):
        item = info(name)
        if item and item.get("rank"):
            points = _rank_points(item["rank"], item.get("size") or 30, maximum)
            score += points
            reasons.append(f"{label} #{item['rank']}")
    if info("hot_search"):
        score += 10
        reasons.append("hot search")
    if info("near_graduation"):
        score += 8
        reasons.append("near graduation")
    if info("new_creation") and (candidate.get("smart_degen_count") or 0) > 0:
        score += 5
        reasons.append("new launch with smart money")
    gecko = info("gecko_trending")
    if gecko and gecko.get("rank"):
        score += _rank_points(gecko["rank"], gecko.get("size") or 20, 10)
        reasons.append(f"GeckoTerminal trending #{gecko['rank']}")
    if info("dex_boost"):
        score += 4
        reasons.append("DexScreener boost (paid)")
        flags.append("paid promotion")

    sm = candidate.get("smart_money") or {}
    if sm.get("buyers"):
        score += min(sm["buyers"], 6) / 6 * 30 + (5 if sm.get("kol_buyers") else 0)
        reasons.append(
            f"{sm.get('smart_buyers', 0)} smart + {sm.get('kol_buyers', 0)} KOL wallets bought "
            f"${sm.get('buy_usd', 0):,.0f} [{sm.get('level')}]"
        )
        if "smart money exiting" in sm.get("flags", []):
            score -= 15
            flags.append("smart money exiting")
    smart_count = candidate.get("smart_degen_count") or 0
    if smart_count:
        score += min(smart_count, 50) / 50 * 10
        reasons.append(f"{smart_count} smart wallets hold/traded")

    c5, c1h = candidate.get("change_5m"), candidate.get("change_1h")
    if c5 is not None and c1h is not None and c5 > 0 and c1h > 0:
        score += min(5.0, (c5 + c1h) / 40)
        reasons.append(f"momentum +{c5:.1f}% 5m / +{c1h:.0f}% 1h")

    group_of = {
        "gmgn_trending_5m": "gmgn_trending", "gmgn_trending_1h": "gmgn_trending",
        "hot_search": "hot_search", "near_graduation": "launchpad",
        "gecko_trending": "gecko_trending", "dex_boost": "dex_boost",
        "smart_money_buys": "smart_money",
    }
    groups = {group_of[name] for name in sources if name in group_of}
    if sm.get("buyers"):
        groups.add("smart_money")
    extra = max(len(groups) - 1, 0)
    if extra:
        score += min(extra * 5, 15)
        reasons.append(f"{len(groups)} independent signals agree")

    # --- risk adjustments ---
    if candidate.get("security_status") == "unverified":
        flags.append("unverified security")
    if candidate.get("is_honeypot"):
        flags.append("HONEYPOT")
        score = min(score, 10)
    rug = candidate.get("rug_ratio")
    if rug is not None and rug >= 0.5:
        score -= 30
        flags.append(f"high rug risk {rug:.0%}")
    elif rug is not None and rug >= 0.3:
        score -= 15
        flags.append(f"rug risk {rug:.0%}")
    if candidate.get("is_wash_trading"):
        score -= 25
        flags.append("wash trading")
    bundler = candidate.get("bundler_rate")
    if bundler is not None and bundler >= 0.5:
        score -= 10
        flags.append(f"bundlers {bundler:.0%}")
    top10 = candidate.get("top10_holder_rate")
    if top10 is not None and top10 >= 0.5:
        score -= 10
        flags.append(f"top10 hold {top10:.0%}")
    liquidity = candidate.get("liquidity_usd")
    if liquidity is not None and liquidity < min_liquidity:
        score -= 20
        flags.append(f"low liquidity ${liquidity:,.0f}")

    return {
        "heat": round(max(0.0, min(score, 100.0)), 1),
        "reasons": reasons,
        "flags": flags,
        "signal_groups": sorted(groups),
    }


def build_ranking(pool: dict[tuple[str, str], dict[str, Any]], min_liquidity: float = 5000) -> list[dict[str, Any]]:
    rows = []
    for candidate in pool.values():
        verdict = score_candidate(candidate, min_liquidity)
        row = {k: v for k, v in candidate.items() if k != "sources"}
        row["sources"] = sorted(candidate["sources"])
        row.update(verdict)
        rows.append(row)
    rows.sort(key=lambda r: r["heat"], reverse=True)
    return rows


async def collect_candidates(
    settings: Settings, client: GmgnClient | None, public: PublicMarkets | None,
    smart_tokens: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    pool: dict[tuple[str, str], dict[str, Any]] = {}
    limit = settings.gmgn_market_row_limit

    if client is not None:
        for chain in settings.gmgn_chain_list:
            for interval, name in (("5m", "gmgn_trending_5m"), ("1h", "gmgn_trending_1h")):
                try:
                    rows = await client.market_trending(chain, interval, limit=limit)
                except GmgnProviderError as exc:
                    LOGGER.warning("GMGN trending %s/%s failed: %s", chain, interval, exc)
                    continue
                for rank, raw in enumerate(rows, start=1):
                    merge_candidate(pool, _token_row(chain, raw), name, rank, len(rows))
            try:
                buckets = await client.market_trenches(chain, types=("new_creation", "near_completion"), limit=limit)
            except GmgnProviderError as exc:
                LOGGER.warning("GMGN trenches %s failed: %s", chain, exc)
                buckets = {}
            for kind, name in (("near_completion", "near_graduation"), ("new_creation", "new_creation")):
                for raw in buckets.get(kind, []):
                    merge_candidate(pool, _token_row(chain, raw), name)
        try:
            rows = await client.market_hot_searches("5m", limit=limit)
            for rank, raw in enumerate(rows, start=1):
                row = _token_row(settings.gmgn_default_chain, raw)
                if row["chain"] in settings.chain_list:
                    merge_candidate(pool, row, "hot_search", rank, len(rows))
        except GmgnProviderError as exc:
            LOGGER.warning("GMGN hot searches failed: %s", exc)

    if public is not None:
        for chain in settings.chain_list:
            rows = await public.gecko_trending(chain)
            for row in rows:
                merge_candidate(pool, row, "gecko_trending", row.get("rank"), len(rows))
        boosted = await public.dexscreener_boosted(settings.chain_list)
        for row in boosted:
            merge_candidate(pool, row, "dex_boost", row.get("rank"), len(boosted))

    for token in smart_tokens:
        if token["chain"] not in settings.chain_list:
            continue
        merge_candidate(
            pool,
            {"chain": token["chain"], "address": token["address"], "symbol": token.get("symbol"),
             "launchpad": token.get("launchpad")},
            "smart_money_buys",
        )
        pool[_key(token["chain"], token["address"])]["smart_money"] = token
    return pool


CHECKED_KEY = "stock_checked"


async def resolve_unnamed_tickers(
    session: AsyncSession, client: GmgnClient | None, pool: dict[tuple[str, str], dict[str, Any]],
    known: set[str], max_lookups: int = 8,
) -> set[str]:
    """Ask GMGN for the real name of nameless tokens that carry a stock ticker.

    Public feeds and smart-money trades give only a ticker. When that ticker is a
    well-known stock symbol (NVDA, SPCX, ...), one `token info` call tells us
    whether it is a tokenized stock or just a memecoin borrowing the ticker. The
    verdict is cached so each address is looked up once.
    """
    if client is None:
        return set()
    stored, _ = await load_snapshot(session, CHECKED_KEY)
    checked = set(stored or [])
    found: set[str] = set()
    lookups = 0
    for candidate in list(pool.values()):
        address = candidate["address"].lower()
        if (
            candidate.get("name") or address in known or address in checked
            or (candidate.get("symbol") or "").upper() not in KNOWN_TICKERS
        ):
            continue
        if lookups >= max_lookups:
            break
        lookups += 1
        try:
            info = await client.token_info(candidate["chain"], candidate["address"])
        except GmgnProviderError:
            continue  # try again next cycle
        name = info.get("name") if isinstance(info, dict) else None
        candidate["name"] = name
        checked.add(address)
        if name_is_stock(name):
            found.add(address)
    if lookups:
        await save_snapshot(session, CHECKED_KEY, sorted(checked))
    return found


CHECKED_DEX_KEY = "stock_checked_dex"
RECHECK_SECONDS = 6 * 3600


async def resolve_unnamed_by_dexscreener(
    session: AsyncSession, public: PublicMarkets | None, pool: dict[tuple[str, str], dict[str, Any]],
    known: set[str], max_lookups: int = 25,
) -> set[str]:
    """Find the real NAME of nameless candidates (smart-money trades only carry a ticker) and report tokenized stocks.

    Any ticker can be a stock ("ANT" = Anthropic), so this does not depend on a list of known tickers: every nameless
    candidate is looked up once (DexScreener, free), smart-money tokens first, and re-checked after 6 hours."""
    if public is None:
        return set()
    import time

    stored, _ = await load_snapshot(session, CHECKED_DEX_KEY)
    checked: dict[str, float] = dict(stored or {}) if isinstance(stored, dict) else {}
    now = time.time()
    todo = [c for c in pool.values() if not c.get("name") and c["address"].lower() not in known
            and now - checked.get(c["address"].lower(), 0) > RECHECK_SECONDS]
    todo.sort(key=lambda c: 0 if c.get("smart_money") else 1)
    found: set[str] = set()
    for candidate in todo[:max_lookups]:
        address = candidate["address"].lower()
        try:
            info = await public.find_token(candidate["address"])
        except Exception:  # a failed lookup is retried next cycle
            continue
        checked[address] = now
        name = info.get("name") if info else None
        if name:
            candidate["name"] = name
            if name_is_stock(name):
                found.add(address)
    if todo:
        checked = {k: v for k, v in checked.items() if now - v < 7 * 86400}
        await save_snapshot(session, CHECKED_DEX_KEY, checked)
    return found


async def refresh_discovery(
    session: AsyncSession, settings: Settings, client: GmgnClient | None,
    public: PublicMarkets | None, alert_service: AlertService | None = None,
) -> dict[str, int]:
    """Rebuild the hot-token ranking, store it for the API, alert on new heat."""
    trades = await recent_trades(session, settings.smart_money_window_minutes)
    smart_tokens = aggregate_tokens(
        trades, min_trade_usd=settings.smart_money_min_trade_usd,
        cluster_min=settings.smart_money_cluster_min_wallets,
    )
    pool = await collect_candidates(settings, client, public, smart_tokens)
    hidden_stocks = 0
    extra = parse_symbols(settings.exclude_symbols)
    if settings.exclude_stocks or extra:
        stored, _ = await load_snapshot(session, STOCKS_KEY)
        known = set(stored or [])
        if settings.exclude_stocks:
            learned = learn_stock_addresses(pool.values())
            learned |= await resolve_unnamed_tickers(session, client, pool, known)
            learned |= await resolve_unnamed_by_dexscreener(session, public, pool, known)
            if learned - known:
                known |= learned
                await save_snapshot(session, STOCKS_KEY, sorted(known))
        for key in [
            k for k, c in pool.items()
            if is_tokenized_stock(
                c["chain"], c.get("symbol"), c.get("name"), c["address"],
                known if settings.exclude_stocks else (), extra,
            )
        ]:
            del pool[key]
            hidden_stocks += 1
    unsafe = unverified_hidden = 0
    if settings.safety_filter:
        checker = SafetyChecker(session, settings, client)
        await checker.load()
        # best candidates first, so the lookup budget is spent where it matters
        order = sorted(
            pool.items(), key=lambda kv: score_candidate(kv[1], settings.discovery_min_liquidity_usd)["heat"],
            reverse=True,
        )
        for key, candidate in order:
            verdict = await checker.check(candidate)
            candidate["security_status"] = verdict.status
            if verdict.status == "blocked":
                del pool[key]
                unsafe += 1
            elif verdict.status == "unverified" and (
                settings.safety_hide_unverified and candidate["chain"] in settings.gmgn_chain_list
            ):
                del pool[key]
                unverified_hidden += 1
        await checker.save()
    ranking = build_ranking(pool, settings.discovery_min_liquidity_usd)[:100]
    await save_snapshot(session, "hot_tokens", ranking)

    alerts = 0
    if alert_service is not None:
        today = datetime.now(UTC).strftime("%Y%m%d")
        for row in ranking:
            if row["heat"] < settings.discovery_alert_score or "HONEYPOT" in row["flags"]:
                continue
            if settings.safety_filter and row.get("security_status") != "ok":
                continue  # alerts only for tokens whose security was actually checked
            event = {
                "type": "GMGN_HOT_TOKEN",
                "chain": row["chain"], "address": row["address"], "symbol": row.get("symbol"),
                "text": (
                    f"{CHAIN_EMOJI.get(row['chain'], '')}{row.get('symbol') or 'token'} heat {row['heat']:.0f} - "
                    f"{'; '.join(row['reasons'][:3])}"
                    + (f" | risk: {', '.join(row['flags'][:2])}" if row["flags"] else "")
                ),
                "usdValue": row.get("market_cap_usd"), "heat": row["heat"], "source": "discovery",
                "market": market_of(row), "flags": list(row["flags"][:3]),
                "details": {"heat": row["heat"], "reasons": list(row["reasons"][:4])},
                "capturedAt": datetime.now(UTC).isoformat(),
            }
            created = await alert_service.create_provider_alert(
                session, event, event_id=f"hot:{row['chain']}:{row['address']}:{today}",
            )
            if created:
                alerts += 1
    return {"candidates": len(pool), "ranked": len(ranking), "alerts": alerts, "stocks_hidden": hidden_stocks,
            "unsafe_hidden": unsafe, "unverified_hidden": unverified_hidden}
