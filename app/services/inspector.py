"""Token inspector: look up any contract, check its safety, and map who holds it.

* ``inspect_token`` pulls token info, security and the top holders from GMGN.
* ``analyze_holders`` is pure: it classifies every holder (pool / dev / bundler / sniper /
  insider / smart money ...), tells HOW each one got the token (bought on the market vs.
  received from another wallet, and from which), links wallets that share a funder or a token
  sender into clusters (what Bubblemap shows) and turns that into a transparent 0-100 risk score.

Nothing here says a token is "safe": the best result is "no red flags found".
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from typing import Any

from app.config.settings import Settings
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.providers.public_markets import PublicMarkets
from app.services.safety import evaluate, normalize_security

LOGGER = logging.getLogger(__name__)
SOL_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
EVM_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
EVM_CHAINS = ("bsc", "base", "eth", "robinhood", "arc", "stable")
CACHE_SECONDS = 120
_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def address_kind(address: str) -> str | None:
    address = address.strip()
    if EVM_RE.match(address):
        return "evm"
    if SOL_RE.match(address):
        return "sol"
    return None


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _roles(holder: dict[str, Any]) -> list[str]:
    tags = {str(t).lower() for t in (holder.get("tags") or [])}
    token_tags = {str(t).lower() for t in (holder.get("maker_token_tags") or [])}
    roles: list[str] = []
    if holder.get("addr_type") == 2 or holder.get("exchange"):
        roles.append("pool")
    if token_tags & {"creator", "dev_team"}:
        roles.append("dev")
    if "bundler" in token_tags:
        roles.append("bundler")
    if "sniper" in token_tags:
        roles.append("sniper")
    if "rat_trader" in token_tags:
        roles.append("insider")
    if "smart_degen" in tags:
        roles.append("smart_money")
    if tags & {"kol", "renowned"}:
        roles.append("kol")
    if "fresh_wallet" in tags:
        roles.append("fresh")
    if "wash_trader" in tags:
        roles.append("wash_trader")
    return roles


def _origin(holder: dict[str, Any], roles: list[str]) -> tuple[str, str | None]:
    """(how the holder got the token, the wallet it came from if it was a transfer)"""
    if "pool" in roles:
        return "pool", None
    received = bool(holder.get("transfer_in")) or "transfer_in" in (holder.get("maker_token_tags") or [])
    if received:
        sender = (holder.get("token_transfer_in") or {}).get("address") or None
        return "received", sender
    if (_num(holder.get("buy_volume_cur")) or 0) > 0 or (_num(holder.get("buy_amount_cur")) or 0) > 0:
        return "bought", None
    return "unknown", None


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, a: str, b: str) -> None:
        self.parent[self.find(a)] = self.find(b)


def analyze_holders(holders: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify holders, link them into clusters and score the distribution."""
    nodes: list[dict[str, Any]] = []
    by_address: dict[str, dict[str, Any]] = {}
    for rank, holder in enumerate(holders, start=1):
        address = holder.get("address")
        if not address:
            continue
        roles = _roles(holder)
        origin, sender = _origin(holder, roles)
        funder = (holder.get("native_transfer") or {}).get("from_address") or None
        node = {
            "rank": rank, "address": address, "pct": float(_num(holder.get("amount_percentage")) or 0),
            "usd": _num(holder.get("usd_value")), "roles": roles, "origin": origin,
            "received_from": sender, "funded_by": funder,
            "bought_usd": _num(holder.get("buy_volume_cur")), "sold_usd": _num(holder.get("sell_volume_cur")),
            "pool": holder.get("exchange") if "pool" in roles else None,
            "name": holder.get("name") or holder.get("twitter_username"),
            "tags": list(holder.get("tags") or []),
            "since": holder.get("start_holding_at"),
        }
        nodes.append(node)
        by_address[address] = node

    # ---- clusters: wallets sharing a funder or a token sender (or linked to each other) ----
    union = _UnionFind()
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for node in nodes:
        if "pool" in node["roles"]:
            continue
        union.find(node["address"])
        for kind, source in (("funder", node["funded_by"]), ("sender", node["received_from"])):
            if not source:
                continue
            groups[(kind, source)].append(node["address"])
            if source in by_address and "pool" not in by_address[source]["roles"]:
                union.union(node["address"], source)  # the source is itself a holder
            else:
                union.union(node["address"], f"ext:{source}")
    cluster_members: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        if "pool" not in node["roles"]:
            cluster_members[union.find(node["address"])].append(node["address"])
    clusters = []
    for index, members in enumerate(
        sorted((m for m in cluster_members.values() if len(m) >= 2),
               key=lambda m: -sum(by_address[a]["pct"] for a in m)), start=1,
    ):
        pct = sum(by_address[a]["pct"] for a in members)
        for address in members:
            by_address[address]["cluster"] = index
        clusters.append({
            "id": index, "wallets": len(members), "pct": round(pct, 4), "members": members,
            "roles": sorted({r for a in members for r in by_address[a]["roles"]}),
        })
    hubs = [
        {"kind": kind, "address": source, "members": sorted(set(members)),
         "pct": round(sum(by_address[a]["pct"] for a in set(members)), 4)}
        for (kind, source), members in groups.items() if len(set(members)) >= 2
    ]
    hubs.sort(key=lambda h: -h["pct"])

    # ---- distribution metrics (pools / LP are excluded: they are not people) ----
    people = [n for n in nodes if "pool" not in n["roles"]]
    pool_pct = sum(n["pct"] for n in nodes if "pool" in n["roles"])

    def share(predicate) -> float:
        return sum(n["pct"] for n in people if predicate(n))

    metrics = {
        "listed_holders": len(nodes),
        "coverage_pct": round(sum(n["pct"] for n in nodes), 4),
        "pool_pct": round(pool_pct, 4),
        "top1_pct": round(max((n["pct"] for n in people), default=0), 4),
        "top10_pct": round(sum(sorted((n["pct"] for n in people), reverse=True)[:10]), 4),
        "bought_pct": round(share(lambda n: n["origin"] == "bought"), 4),
        "received_pct": round(share(lambda n: n["origin"] == "received"), 4),
        "bundler_pct": round(share(lambda n: "bundler" in n["roles"]), 4),
        "sniper_pct": round(share(lambda n: "sniper" in n["roles"]), 4),
        "insider_pct": round(share(lambda n: "insider" in n["roles"]), 4),
        "dev_pct": round(share(lambda n: "dev" in n["roles"]), 4),
        "fresh_pct": round(share(lambda n: "fresh" in n["roles"]), 4),
        "wash_trader_wallets": sum(1 for n in people if "wash_trader" in n["roles"]),
        "smart_money_wallets": sum(1 for n in people if "smart_money" in n["roles"]),
        "kol_wallets": sum(1 for n in people if "kol" in n["roles"]),
        "largest_cluster_pct": clusters[0]["pct"] if clusters else 0.0,
        "largest_cluster_wallets": clusters[0]["wallets"] if clusters else 0,
        "clusters": len(clusters),
    }
    receivers = sorted((n for n in people if n["origin"] == "received"), key=lambda n: -n["pct"])
    metrics["received_wallets"] = len(receivers)
    metrics["received_top"] = [{"address": n["address"], "pct": round(n["pct"], 4), "received_from": n["received_from"],
                                "name": n["name"], "roles": n["roles"]} for n in receivers[:5]]
    risk, reasons = holder_risk(metrics)
    level = "danger" if risk >= 55 else "caution" if risk >= 15 else "low"
    return {"nodes": nodes, "clusters": clusters, "hubs": hubs[:40], "metrics": metrics,
            "risk": {"score": risk, "level": level, "reasons": reasons}}


def holder_risk(m: dict[str, Any]) -> tuple[int, list[str]]:
    """Transparent additive score: every point has a stated reason."""
    score, reasons = 0, []

    def add(points: int, text: str) -> None:
        nonlocal score
        score += points
        reasons.append(f"+{points} {text}")

    cluster = m["largest_cluster_pct"]
    if cluster >= 0.30:
        add(40, f"one linked cluster of {m['largest_cluster_wallets']} wallets holds {cluster:.0%}")
    elif cluster >= 0.20:
        add(30, f"one linked cluster holds {cluster:.0%} of supply")
    elif cluster >= 0.10:
        add(15, f"one linked cluster holds {cluster:.0%} of supply")
    bundler = m["bundler_pct"]
    if bundler >= 0.40:
        add(30, f"bundler wallets hold {bundler:.0%}")
    elif bundler >= 0.20:
        add(20, f"bundler wallets hold {bundler:.0%}")
    elif bundler >= 0.10:
        add(10, f"bundler wallets hold {bundler:.0%}")
    received = m["received_pct"]
    if received >= 0.40:
        add(25, f"{received:.0%} of supply was received by transfer, not bought")
    elif received >= 0.20:
        add(15, f"{received:.0%} of supply was received by transfer, not bought")
    top10 = m["top10_pct"]
    if top10 >= 0.50:
        add(25, f"top 10 wallets hold {top10:.0%}")
    elif top10 >= 0.35:
        add(15, f"top 10 wallets hold {top10:.0%}")
    dev = m["dev_pct"]
    if dev >= 0.10:
        add(20, f"creator/dev wallets hold {dev:.0%}")
    elif dev >= 0.05:
        add(10, f"creator/dev wallets hold {dev:.0%}")
    if m["insider_pct"] >= 0.10:
        add(15, f"insider (rat trader) wallets hold {m['insider_pct']:.0%}")
    if m["sniper_pct"] >= 0.15:
        add(10, f"snipers hold {m['sniper_pct']:.0%}")
    if m["fresh_pct"] >= 0.30:
        add(10, f"fresh wallets hold {m['fresh_pct']:.0%}")
    return min(score, 100), reasons


def _info_fields(info: dict[str, Any]) -> dict[str, Any]:
    stat = info.get("stat") or {}
    return {
        "liquidity_usd": _num(info.get("liquidity")),
        "top10_holder_rate": stat.get("top_10_holder_rate"),
    }


def overall_verdict(gate: dict[str, Any], holders: dict[str, Any] | None) -> dict[str, Any]:
    """Combine the hard-stop gate and the holder analysis into one plain verdict."""
    reasons = list(gate["reasons"])
    level = "danger" if gate["status"] == "blocked" else "clear"
    risk = holders["risk"] if holders else None
    if risk:
        if risk["level"] == "danger":
            level = "danger"
            reasons.append(f"holder distribution looks dangerous (risk {risk['score']}/100)")
        elif risk["level"] == "caution" and level != "danger":
            level = "caution"
            reasons.append(f"holder distribution needs care (risk {risk['score']}/100)")
    if level == "clear" and gate["status"] == "unverified":
        level = "caution"
        reasons.append("security data unavailable for this token")
    if holders is None and level == "clear":
        level = "caution"
        reasons.append("holder data unavailable")
    labels = {"danger": "DANGER - avoid", "caution": "CAUTION - check manually",
              "clear": "No red flags found (not a guarantee)"}
    return {"level": level, "label": labels[level], "reasons": reasons}


async def resolve_token(address: str) -> dict[str, Any] | None:
    """Fast chain/symbol lookup for any contract (DexScreener; costs no GMGN requests)."""
    if address_kind(address) is None:
        return None
    public = PublicMarkets()
    try:
        return await public.find_token(address.strip())
    finally:
        await public.aclose()


def _is_rate_limit(exc: Exception) -> bool:
    return "rate limit" in str(exc).lower() or "queue is full" in str(exc).lower()


async def _is_elysium(address: str) -> bool:
    found = await resolve_token(address)
    return bool(found and found.get("chain") == "elysium")


async def inspect_elysium(settings: Settings, address: str) -> dict[str, Any]:
    """Report for an Elysium token. GMGN has no Elysium data, so it is built from GeckoTerminal (price, liquidity, volume, pools)
    and the Elyscan explorer (name, supply, holder count). There is no holder list and no security scan for this chain: the
    verdict says so instead of passing the token."""
    from app.providers.elysium import ElysiumClient, ElysiumError

    public = PublicMarkets()
    try:
        pools = await public.gecko_token_pools("elysium", address) or []
    finally:
        await public.aclose()
    meta: dict[str, Any] = {}
    meta_error = None
    if settings.elyscan_api_key:
        ely = ElysiumClient(settings.elyscan_api_key)
        try:
            meta = await ely.token(address) or {}
        except ElysiumError as exc:
            meta_error = str(exc)[:120]
        finally:
            await ely.aclose()
    else:
        meta_error = "ELYSCAN_API_KEY is not set"
    if not pools and not meta:
        raise GmgnProviderError(f"Token not found on Elysium ({meta_error or 'no pools listed'})")
    top = pools[0] if pools else {}
    decimals = int(meta.get("decimals") or 18)
    supply = _num(meta.get("totalSupply"))
    supply = supply / 10 ** decimals if supply is not None else None
    price = top.get("price_usd")
    gecko_cap = top.get("market_cap_usd")
    holders = int(meta["holders"]) if str(meta.get("holders") or "").isdigit() else None
    gate = evaluate("elysium", {"liquidity_usd": sum(p.get("liquidity_usd") or 0 for p in pools) or None}, settings)
    reasons = ["Elysium: no GMGN security scan (honeypot, taxes, mint) and no holder list exist for this chain - check the contract manually"]
    report = {
        "chain": "elysium", "address": meta.get("address") or address, "name": meta.get("name"), "symbol": meta.get("symbol") or top.get("symbol"),
        "logo": None, "launchpad": None, "created_at": top.get("created_at"), "price_usd": price,
        "market_cap_usd": gecko_cap or (price * supply if price and supply else None),
        "liquidity_usd": sum(p.get("liquidity_usd") or 0 for p in pools) or None,
        "volume_24h_usd": sum(p.get("volume_usd") or 0 for p in pools) or None,
        "fdv_usd": price * supply if price and supply else None,
        "activity_24h": {"buys": sum(p.get("buys_24h") or 0 for p in pools) or None, "sells": sum(p.get("sells_24h") or 0 for p in pools) or None,
                         "buy_volume_usd": None, "sell_volume_usd": None},
        "change": {"5m": top.get("change_5m"), "1h": top.get("change_1h")},
        "holder_count": holders,
        "stats": {k: None for k in ("top_10_holder_rate", "bot_degen_rate", "fresh_wallet_rate", "creator_hold_rate", "bundler_trader_rate")},
        "links": {},
        "security": {},
        "gate": {"status": gate.status, "reasons": gate.reasons},
        "holders": None,
        "holders_error": "Elysium: the explorer API gives the holder count only, not the holder list",
        "pools": [{"pool": p.get("pool"), "dex": p.get("dex"), "liquidity_usd": p.get("liquidity_usd"), "volume_24h_usd": p.get("volume_usd")} for p in pools[:8]],
        "sources": ["GeckoTerminal pools"] + (["Elyscan token summary"] if meta else []),
        "notes": ([f"Elyscan unavailable: {meta_error}"] if meta_error else []) + ["see the Elysium tab for wallet flow, holder growth and traders"],
    }
    verdict = overall_verdict(report["gate"], None)
    verdict["reasons"] = reasons + [r for r in verdict["reasons"] if r != "holder data unavailable"]
    if verdict["level"] == "clear":
        verdict.update(level="caution", label="CAUTION - check manually")
    report["verdict"] = verdict
    return report


async def _find_chain(client: GmgnClient, address: str, settings: Settings) -> tuple[str, dict[str, Any]]:
    kind = address_kind(address)
    if kind == "sol":
        return "sol", await client.token_info("sol", address)
    candidates = [c for c in EVM_CHAINS if c in settings.gmgn_chain_list] or list(EVM_CHAINS)
    found = await resolve_token(address)  # one free lookup instead of up to 4 GMGN calls
    if found and found["chain"] in EVM_CHAINS:
        candidates = [found["chain"]] + [c for c in candidates if c != found["chain"]]
    last: Exception | None = None
    for chain in candidates:
        try:
            info = await client.token_info(chain, address)
        except GmgnProviderError as exc:
            if _is_rate_limit(exc):
                raise  # say "rate limit", not a misleading "token not found"
            last = exc
            continue
        if isinstance(info, dict) and (info.get("symbol") or info.get("name")):
            return chain, info
    raise GmgnProviderError(f"Token not found on any supported chain ({last})")


async def inspect_token(
    client: GmgnClient, settings: Settings, address: str, chain: str | None = None,
    holders_limit: int = 100,
) -> dict[str, Any]:
    """Full report for one contract. Raises GmgnProviderError / ValueError."""
    address = address.strip()
    if address_kind(address) is None:
        raise ValueError("That does not look like a token contract address.")
    cached = _cache.get((chain or "auto", address.lower()))
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    if chain == "elysium" or (not chain or chain == "auto") and address_kind(address) == "evm" and await _is_elysium(address):
        report = await inspect_elysium(settings, address)
        _cache[("elysium", address.lower())] = _cache[(chain or "auto", address.lower())] = (time.monotonic(), report)
        return report
    if chain and chain != "auto":
        info = await client.token_info(chain, address)
    else:
        chain, info = await _find_chain(client, address, settings)
    if not isinstance(info, dict) or not (info.get("symbol") or info.get("name")):
        raise GmgnProviderError("Token not found.")
    try:
        security = await client.token_security(chain, address)
    except GmgnProviderError as exc:
        security = {}
        LOGGER.warning("security lookup failed for %s:%s: %s", chain, address, exc)
    holders_error: str | None = None
    try:
        holder_rows = await client.token_holders(chain, address, limit=holders_limit)
    except GmgnProviderError as exc:
        holder_rows, holders_error = [], str(exc)[:200]
        LOGGER.warning("holders lookup failed for %s:%s: %s", chain, address, exc)

    fields = {**normalize_security(security if isinstance(security, dict) else {}), **_info_fields(info)}
    if isinstance(security, dict) and "honeypot" in security:
        fields.setdefault("honeypot", security.get("honeypot"))
    gate = evaluate(chain, fields, settings)
    analysis = analyze_holders(holder_rows) if holder_rows else None
    price = info.get("price") if isinstance(info.get("price"), dict) else {}
    supply = _num(info.get("circulating_supply")) or _num(info.get("total_supply"))
    unit_price = _num(price.get("price"))
    stat = info.get("stat") or {}
    report = {
        "chain": chain, "address": info.get("address") or address,
        "name": info.get("name"), "symbol": info.get("symbol"), "logo": info.get("logo"),
        "launchpad": info.get("launchpad_platform") or info.get("launchpad"),
        "created_at": info.get("creation_timestamp") or info.get("open_timestamp"),
        "price_usd": unit_price,
        "market_cap_usd": unit_price * supply if unit_price and supply else _num(info.get("market_cap")),
        "liquidity_usd": _num(info.get("liquidity")),
        "volume_24h_usd": _num(price.get("volume_24h")),
        "fdv_usd": (unit_price * _num(info.get("total_supply"))) if unit_price and _num(info.get("total_supply")) else None,
        "activity_24h": {"buys": _num(price.get("buys_24h")), "sells": _num(price.get("sells_24h")),
                         "buy_volume_usd": _num(price.get("buy_volume_24h")), "sell_volume_usd": _num(price.get("sell_volume_24h"))},
        "change": {k: None for k in ("5m", "1h")},
        "holder_count": info.get("holder_count") or stat.get("holder_count"),
        "stats": {
            "top_10_holder_rate": _num(stat.get("top_10_holder_rate")),
            "bot_degen_rate": _num(stat.get("bot_degen_rate")),
            "fresh_wallet_rate": _num(stat.get("fresh_wallet_rate")),
            "creator_hold_rate": _num(stat.get("creator_hold_rate")),
            "bundler_trader_rate": _num(stat.get("top_bundler_trader_percentage")),
            "entrapment_rate": _num(stat.get("top_entrapment_trader_percentage")),   # share of top traders stuck at a loss
            "sniper70_hold_rate": _num(stat.get("top70_sniper_hold_rate")),
        },
        "dev": {   # the creator: what he launched before, whether he still holds, and signs of a copied project
            "created_count": _num(stat.get("creator_created_count")),
            "open_count": _num((info.get("dev") or {}).get("creator_open_count")),
            "status": (info.get("dev") or {}).get("creator_token_status"),
            "cto": bool((info.get("dev") or {}).get("cto_flag")),
            "image_dup_count": _num(info.get("image_dup_count")),
        },
        "links": {k: v for k, v in (info.get("link") or {}).items() if k in {"twitter_username", "website", "telegram"} and v},
        "security": {
            k: fields.get(k) for k in (
                "honeypot", "is_honeypot", "buy_tax", "sell_tax", "renounced_mint",
                "renounced_freeze_account", "is_blacklist", "can_not_sell", "open_source", "owner_renounced",
                "burn_status", "creator_token_status", "rug_ratio", "is_wash_trading") if fields.get(k) is not None
        },
        "gate": {"status": gate.status, "reasons": gate.reasons},
        "holders": analysis,
        "holders_error": holders_error,
    }
    prices = (info.get("price") or {}) if isinstance(info.get("price"), dict) else {}
    now_price, p5, p1h = _num(prices.get("price")), _num(prices.get("price_5m")), _num(prices.get("price_1h"))
    if now_price and p5:
        report["change"]["5m"] = round((now_price / p5 - 1) * 100, 2)
    if now_price and p1h:
        report["change"]["1h"] = round((now_price / p1h - 1) * 100, 2)
    report["verdict"] = overall_verdict(report["gate"], analysis)
    _cache[(chain, address.lower())] = _cache[(chain or "auto", address.lower())] = (time.monotonic(), report)
    return report
