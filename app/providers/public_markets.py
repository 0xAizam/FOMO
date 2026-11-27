"""Keyless public market feeds used to cross-check GMGN's trending list.

* GeckoTerminal ``trending_pools`` - organic trending pools per network.
* DexScreener ``token-boosts/top`` - paid promotion, so it is a weak signal and
  is flagged as such by the discovery scorer.

Neither needs an API key. Both are best-effort: any failure returns an empty
list and never raises, so the GMGN pipeline keeps working on its own.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

LOGGER = logging.getLogger(__name__)

GECKO_BASE = "https://api.geckoterminal.com/api/v2"
DEXSCREENER_BASE = "https://api.dexscreener.com"

# our chain code -> GeckoTerminal network id / DexScreener chainId
GECKO_NETWORKS = {"sol": "solana", "eth": "eth", "base": "base", "bsc": "bsc", "robinhood": "robinhood", "elysium": "elysium"}
DEXSCREENER_CHAINS = {
    "sol": "solana", "eth": "ethereum", "base": "base", "bsc": "bsc",
    "robinhood": "robinhood", "elysium": "elysium", "arc": "arc",
}
DEXSCREENER_REVERSE = {value: key for key, value in DEXSCREENER_CHAINS.items()}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_gecko_pool(chain: str, pool: dict[str, Any], rank: int) -> dict[str, Any] | None:
    """Turn one GeckoTerminal trending pool into the shared token-row shape."""
    attrs = pool.get("attributes") or {}
    base = ((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}
    token_id = str(base.get("id") or "")
    address = token_id.split("_", 1)[1] if "_" in token_id else None
    if not address:
        return None
    name = str(attrs.get("name") or "")
    symbol = name.split(" / ")[0].strip() or None
    change = attrs.get("price_change_percentage") or {}
    volume = attrs.get("volume_usd") or {}
    txns = (attrs.get("transactions") or {}).get("h1") or {}
    return {
        "chain": chain,
        "address": address,
        "symbol": symbol,
        "price_usd": _num(attrs.get("base_token_price_usd")),
        "market_cap_usd": _num(attrs.get("market_cap_usd")) or _num(attrs.get("fdv_usd")),
        "liquidity_usd": _num(attrs.get("reserve_in_usd")),
        "volume_usd": _num(volume.get("h24")),
        "volume_1h_usd": _num(volume.get("h1")),
        "change_5m": _num(change.get("m5")),
        "change_1h": _num(change.get("h1")),
        "change_24h": _num(change.get("h24")),
        "buys_1h": txns.get("buys"),
        "sells_1h": txns.get("sells"),
        "created_at": attrs.get("pool_created_at"),
        "rank": rank,
    }


def parse_dexscreener_pair(chain: str, pair: dict[str, Any]) -> dict[str, Any] | None:
    base = pair.get("baseToken") or {}
    address = base.get("address")
    if not address:
        return None
    change = pair.get("priceChange") or {}
    volume = pair.get("volume") or {}
    return {
        "chain": chain,
        "address": address,
        "symbol": base.get("symbol"),
        "price_usd": _num(pair.get("priceUsd")),
        "market_cap_usd": _num(pair.get("marketCap")) or _num(pair.get("fdv")),
        "liquidity_usd": _num((pair.get("liquidity") or {}).get("usd")),
        "volume_usd": _num(volume.get("h24")),
        "volume_1h_usd": _num(volume.get("h1")),
        "change_5m": _num(change.get("m5")),
        "change_1h": _num(change.get("h1")),
        "change_24h": _num(change.get("h24")),
    }


class PublicMarkets:
    def __init__(self, timeout_seconds: float = 15, client: httpx.AsyncClient | None = None) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds, headers={"Accept": "application/json", "User-Agent": "token-radar/1.0"}
        )
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, url: str, **params: Any) -> Any:
        try:
            response = await self._client.get(url, params=params or None)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            LOGGER.warning("public feed %s failed: %s", url, type(exc).__name__)
            return None

    async def find_token(self, address: str) -> dict[str, Any] | None:
        """Identify a contract (chain, symbol, name) from DexScreener - free, no GMGN quota."""
        payload = await self._get(f"{DEXSCREENER_BASE}/latest/dex/tokens/{address}")
        pairs = payload.get("pairs") if isinstance(payload, dict) else None
        best: dict[str, Any] | None = None
        best_liq = -1.0
        for pair in pairs or []:
            chain = DEXSCREENER_REVERSE.get(str(pair.get("chainId")))
            base = pair.get("baseToken") or {}
            if not chain or str(base.get("address", "")).lower() != address.lower():
                continue
            liquidity = _num((pair.get("liquidity") or {}).get("usd")) or 0.0
            if liquidity > best_liq:
                best_liq = liquidity
                best = {"chain": chain, "address": base.get("address") or address,
                        "symbol": base.get("symbol"), "name": base.get("name"), "liquidity_usd": liquidity}
        return best

    async def gecko_trending(self, chain: str, limit: int = 20) -> list[dict[str, Any]]:
        network = GECKO_NETWORKS.get(chain)
        if not network:
            return []
        payload = await self._get(f"{GECKO_BASE}/networks/{network}/trending_pools")
        pools = payload.get("data") if isinstance(payload, dict) else None
        rows: list[dict[str, Any]] = []
        for index, pool in enumerate(pools or [], start=1):
            row = parse_gecko_pool(chain, pool, index) if isinstance(pool, dict) else None
            if row:
                rows.append(row)
            if len(rows) >= limit:
                break
        return rows

    async def dexscreener_boosted(self, chains: list[str], limit: int = 20) -> list[dict[str, Any]]:
        """Most-boosted tokens (paid promotion) on the requested chains, enriched
        with pair metrics from DexScreener's token endpoint."""
        payload: list[Any] = []
        for feed in ("top", "latest"):
            data = await self._get(f"{DEXSCREENER_BASE}/token-boosts/{feed}/v1")
            if isinstance(data, list):
                payload.extend(data)
        if not payload:
            return []
        picked: dict[str, list[str]] = {}
        for item in payload:
            chain = DEXSCREENER_REVERSE.get(str(item.get("chainId")))
            address = item.get("tokenAddress")
            if chain in chains and address:
                picked.setdefault(chain, [])
                if address not in picked[chain] and len(picked[chain]) < limit:
                    picked[chain].append(address)
        rows: list[dict[str, Any]] = []
        for chain, addresses in picked.items():
            pairs = await self._get(
                f"{DEXSCREENER_BASE}/tokens/v1/{DEXSCREENER_CHAINS[chain]}/{','.join(addresses[:30])}"
            )
            best: dict[str, dict[str, Any]] = {}
            for pair in pairs if isinstance(pairs, list) else []:
                row = parse_dexscreener_pair(chain, pair)
                if not row:
                    continue
                key = str(row["address"])
                if key not in best or (row.get("liquidity_usd") or 0) > (best[key].get("liquidity_usd") or 0):
                    best[key] = row
            for rank, address in enumerate(addresses, start=1):
                if address in best:
                    rows.append({**best[address], "rank": rank})
        return rows
