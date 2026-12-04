"""Keyless public market feeds used to cross-check GMGN's trending list.

* GeckoTerminal ``trending_pools`` - organic trending pools per network.
* DexScreener ``token-boosts/top`` - paid promotion, so it is a weak signal and
  is flagged as such by the discovery scorer.

Neither needs an API key. Both are best-effort: any failure returns an empty
list and never raises, so the GMGN pipeline keeps working on its own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from app.services import provider_health
from app.utils.retry import Retryable, retry_async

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
GECKO_REVERSE = {value: key for key, value in GECKO_NETWORKS.items()}


class ProviderError(Exception):
    """A public feed could not answer (after retries). Only the reason TYPE is kept, never a URL."""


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


MAJOR_SYMBOLS = {"USDC", "USDT", "USDT0", "USDE", "DAI", "WHYPE", "HYPE", "WETH", "ETH", "WBTC", "BTC", "WBNB", "BNB", "WSOL", "SOL", "USD"}


def parse_gecko_pool_subject(chain: str, pool: dict[str, Any], rank: int) -> dict[str, Any] | None:
    """Like :func:`parse_gecko_pool`, but when the pool is X / major (USDC, WHYPE, ...) the token of interest is the other side:
    a pool called "USDC / FOO" is a market in FOO, so FOO is the row, priced from the quote side."""
    attrs = pool.get("attributes") or {}
    rels = pool.get("relationships") or {}
    symbols = [part.strip() for part in str(attrs.get("name") or "").split("/")]
    base_symbol = symbols[0].upper() if symbols else ""
    quote_symbol = symbols[1].split()[0].upper() if len(symbols) > 1 and symbols[1].split() else ""
    row = parse_gecko_pool(chain, pool, rank)
    if row is None:
        return None
    if base_symbol in MAJOR_SYMBOLS and quote_symbol and quote_symbol not in MAJOR_SYMBOLS:
        quote = (rels.get("quote_token") or {}).get("data") or {}
        token_id = str(quote.get("id") or "")
        address = token_id.split("_", 1)[1] if "_" in token_id else None
        if not address:
            return None
        row["address"], row["symbol"] = address, symbols[1].split()[0]
        row["price_usd"] = _num(attrs.get("quote_token_price_usd"))
    elif base_symbol in MAJOR_SYMBOLS and (not quote_symbol or quote_symbol in MAJOR_SYMBOLS):
        return None  # a pool of two majors: no token to follow
    day = (attrs.get("transactions") or {}).get("h24") or {}
    row["pool"] = str(attrs.get("address") or "").lower() or None
    row["dex"] = (((rels.get("dex") or {}).get("data") or {}).get("id"))
    row["buys_24h"], row["sells_24h"] = day.get("buys"), day.get("sells")
    row["buyers_24h"], row["sellers_24h"] = day.get("buyers"), day.get("sellers")
    return row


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

    retry_attempts = 3
    retry_base_seconds = 0.5

    @staticmethod
    def _provider_of(url: str) -> str:
        return "geckoterminal" if "geckoterminal" in url else "dexscreener" if "dexscreener" in url else "public_feed"

    async def _request(self, url: str, **params: Any) -> Any:
        """GET with exponential backoff on transport errors, 429 and 5xx (honouring Retry-After); records provider health.
        Raises ProviderError when it still fails."""
        provider = self._provider_of(url)

        async def once() -> Any:
            started = time.monotonic()
            try:
                response = await self._client.get(url, params=params or None)
            except httpx.TransportError as exc:
                provider_health.record(provider, False, (time.monotonic() - started) * 1000, type(exc).__name__)
                raise Retryable(type(exc).__name__) from exc
            ms = (time.monotonic() - started) * 1000
            code = response.status_code
            if code == 429 or code >= 500:
                try:
                    wait = float(response.headers.get("retry-after", ""))
                except ValueError:
                    wait = None
                provider_health.record(provider, False, ms, f"HTTP{code}", rate_limited=code == 429)
                raise Retryable(f"HTTP {code}", retry_after=wait)
            if code >= 400:
                provider_health.record(provider, False, ms, f"HTTP{code}")
                raise ProviderError(f"HTTP {code}")
            try:
                data = response.json()
            except ValueError as exc:
                provider_health.record(provider, False, ms, "InvalidJSON")
                raise ProviderError("invalid JSON") from exc
            provider_health.record(provider, True, ms)
            return data

        try:
            return await retry_async(once, attempts=self.retry_attempts, base=self.retry_base_seconds)
        except Retryable as exc:
            raise ProviderError(str(exc)) from exc

    async def _get(self, url: str, **params: Any) -> Any:
        try:
            return await self._request(url, **params)
        except ProviderError as exc:
            LOGGER.warning("public feed %s failed: %s", self._provider_of(url), exc)
            return None

    async def find_token(self, address: str) -> dict[str, Any] | None:
        """Identify a contract (chain, symbol, name) from DexScreener - free, no GMGN quota."""
        try:
            payload = await self._request(f"{DEXSCREENER_BASE}/latest/dex/tokens/{address}")
        except ProviderError as exc:
            LOGGER.warning("DexScreener could not identify the contract (%s); trying GeckoTerminal", exc)
            provider_health.record_failover("dexscreener", "geckoterminal")
            return await self._find_token_gecko(address)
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

    async def market_snapshot(self, chain: str, address: str) -> dict[str, Any] | None:
        """Market cap, price, liquidity, volume and price changes of one token right now: DexScreener's deepest pair,
        GeckoTerminal's deepest pool when DexScreener has nothing. None when neither knows the token."""
        dex_chain = DEXSCREENER_CHAINS.get(chain)
        if dex_chain:
            pairs = await self._get(f"{DEXSCREENER_BASE}/tokens/v1/{dex_chain}/{address}")
            rows = [r for pair in (pairs if isinstance(pairs, list) else [])
                    if (r := parse_dexscreener_pair(chain, pair)) and str(r["address"]).lower() == address.lower()]
            if rows:
                return max(rows, key=lambda r: r.get("liquidity_usd") or 0)
        pools = await self.gecko_token_pools(chain, address) if chain in GECKO_NETWORKS else None
        return max(pools, key=lambda r: r.get("liquidity_usd") or 0) if pools else None

    async def token_socials(self, chain: str, addresses: list[str]) -> dict[str, dict[str, str]] | None:
        """X / website / Telegram links per token (lower-case address -> links) from DexScreener's pair info.
        None when the chain is unknown to DexScreener or the request failed (so the caller does not cache a miss)."""
        from app.services.token_socials import from_dexscreener_info

        dex_chain = DEXSCREENER_CHAINS.get(chain)
        if not dex_chain or not addresses:
            return None
        pairs = await self._get(f"{DEXSCREENER_BASE}/tokens/v1/{dex_chain}/{','.join(addresses[:30])}")
        if not isinstance(pairs, list):
            return None
        out: dict[str, dict[str, str]] = {}
        for pair in pairs:
            address = str((pair.get("baseToken") or {}).get("address") or "").lower()
            links = from_dexscreener_info(pair.get("info"))
            if address and links and len(links) > len(out.get(address, {})):
                out[address] = links
        return out

    async def _find_token_gecko(self, address: str) -> dict[str, Any] | None:
        """Failover identification through GeckoTerminal's pool search (same result shape as DexScreener's)."""
        payload = await self._get(f"{GECKO_BASE}/search/pools", query=address)
        best: dict[str, Any] | None = None
        best_liq = -1.0
        for pool in (payload.get("data") if isinstance(payload, dict) else None) or []:
            base = (((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
            network, _, token = base.partition("_")
            chain = GECKO_REVERSE.get(network)
            if not chain or token.lower() != address.lower():
                continue
            attrs = pool.get("attributes") or {}
            liquidity = _num(attrs.get("reserve_in_usd")) or 0.0
            if liquidity > best_liq:
                best_liq = liquidity
                symbol = str(attrs.get("name") or "").split(" / ")[0].strip() or None
                best = {"chain": chain, "address": token, "symbol": symbol, "name": None, "liquidity_usd": liquidity}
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

    async def gecko_catalog(self, chain: str, pages: int = 10, new_pages: int = 3) -> list[dict[str, Any]]:
        """Every token GeckoTerminal lists for the network: the biggest pools (up to ``pages`` x 20) plus the newest ones.
        One row per token (its deepest pool), so a chain without GMGN data still gets a complete token list."""
        network = GECKO_NETWORKS.get(chain)
        if not network:
            return []
        best: dict[str, dict[str, Any]] = {}
        for kind, count in (("pools", pages), ("new_pools", new_pages)):
            for page in range(1, count + 1):
                payload = await self._get(f"{GECKO_BASE}/networks/{network}/{kind}", page=page)
                pools = payload.get("data") if isinstance(payload, dict) else None
                if not pools:
                    break
                for index, pool in enumerate(pools, start=1):
                    row = parse_gecko_pool_subject(chain, pool, (page - 1) * 20 + index) if isinstance(pool, dict) else None
                    if row is None:
                        continue
                    key = row["address"].lower()
                    if key not in best or (row.get("liquidity_usd") or 0) > (best[key].get("liquidity_usd") or 0):
                        best[key] = row
                await asyncio.sleep(2.2)  # the free tier allows about 30 requests a minute
        return sorted(best.values(), key=lambda r: -(r.get("liquidity_usd") or 0))

    async def gecko_token_pools(self, chain: str, address: str) -> list[dict[str, Any]] | None:
        """Every pool of one token, as rows seen from that token (deepest first). None when the feed did not answer."""
        network = GECKO_NETWORKS.get(chain)
        if not network:
            return None
        payload = await self._get(f"{GECKO_BASE}/networks/{network}/tokens/{address}/pools")
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None
        rows = [r for r in (parse_gecko_pool_subject(chain, p, i) for i, p in enumerate(payload["data"], start=1) if isinstance(p, dict)) if r]
        rows = [r for r in rows if r["address"].lower() == address.lower()]
        return sorted(rows, key=lambda r: -(r.get("liquidity_usd") or 0))

    async def gecko_ohlcv(self, chain: str, pool: str, resolution: str, token: str, limit: int = 300) -> list[dict[str, float]] | None:
        """USD candles of ``token`` in one pool ({t, o, h, l, c, v}, oldest first). None when the feed did not answer."""
        network = GECKO_NETWORKS.get(chain)
        frames = {"1m": ("minute", 1), "5m": ("minute", 5), "15m": ("minute", 15), "1h": ("hour", 1), "4h": ("hour", 4)}
        if not network or resolution not in frames:
            return None
        frame, aggregate = frames[resolution]
        payload = await self._get(f"{GECKO_BASE}/networks/{network}/pools/{pool}/ohlcv/{frame}", aggregate=aggregate, limit=limit, currency="usd", token=token)
        rows = (((payload or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None
        out = []
        for r in rows:
            if isinstance(r, list) and len(r) >= 6 and all(_num(x) is not None for x in r[:5]) and _num(r[2]) >= _num(r[3]):
                out.append({"t": int(_num(r[0])), "o": _num(r[1]), "h": _num(r[2]), "l": _num(r[3]), "c": _num(r[4]), "v": _num(r[5]) or 0.0})
        return sorted(out, key=lambda c: c["t"])

    async def gecko_trades(self, chain: str, pool: str, min_usd: float = 100) -> list[dict[str, Any]] | None:
        """The pool's last 300 trades above ``min_usd`` (wallet, direction, tokens, USD). None when the feed did not answer."""
        network = GECKO_NETWORKS.get(chain)
        if not network or not pool:
            return None
        payload = await self._get(f"{GECKO_BASE}/networks/{network}/pools/{pool}/trades", trade_volume_in_usd_greater_than=min_usd)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return None
        return [{"id": t.get("id"), **(t.get("attributes") or {})} for t in payload["data"] if isinstance(t, dict)]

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
