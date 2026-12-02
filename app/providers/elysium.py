"""Elysium on-chain data: the Elyscan explorer API (token and address summaries, with the user's key) and the chain's JSON-RPC
(swap events of the DEX pools).

* Elyscan: ``https://elyscan.live/api/v1/...`` - key in ``ELYSCAN_API_KEY`` (sent as the ``X-API-Key`` header, never in a URL or a log).
  Free tier: 120 requests a minute, 5 a second. Only summaries exist (no holder list, no transfer list).
* RPC: ``https://rpc.elyscan.live`` - ``eth_getLogs`` is limited to 20 000 blocks and 8 000 results per call; blocks come about
  every 0.1 s, so the reader walks forward in small block windows.

Swap decoding (all amounts are raw integers; the caller scales them by the token decimals):

* Uniswap V2 ``Swap(sender, amount0In, amount1In, amount0Out, amount1Out, to)``: token into the pool = In, out of it = Out.
* Uniswap/Ramses V3 ``Swap(sender, recipient, int256 amount0, int256 amount1, ...)``: positive = the pool received it.
* Uniswap V4 / Montra ``Swap(PoolId id, sender, int128 amount0, int128 amount1, ...)``: emitted by the pool manager, raw sign.

Wallet trades are NOT built from these logs: most Elysium pools are V4-style (Montra), whose token order and sign would have to be
guessed. ``app.services.elysium`` takes wallet trades from GeckoTerminal's labelled trade feed instead and uses the RPC for the
chain head; the decoder is kept for direct checks.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

LOGGER = logging.getLogger(__name__)

ELYSCAN = "https://elyscan.live/api/v1"
RPC = "https://rpc.elyscan.live"
CHAIN_ID = 99901
MAX_LOG_RANGE = 20_000

TOPIC_V2 = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
TOPIC_V3 = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
TOPIC_V4 = "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f"


class ElysiumError(RuntimeError):
    pass


class TooManyResults(ElysiumError):
    """eth_getLogs refused the window because it holds more than 8 000 events: split it."""


def _signed(word: str) -> int:
    value = int(word, 16)
    return value - (1 << 256) if value >= 1 << 255 else value


def _words(data: str) -> list[str]:
    raw = data[2:] if data.startswith("0x") else data
    return [raw[i:i + 64] for i in range(0, len(raw), 64)]


def decode_swap(log: dict[str, Any]) -> dict[str, Any] | None:
    """``{"kind", "pool", "amount0", "amount1", "block", "tx", "index"}`` where amountN > 0 means the POOL received tokenN
    (V2 and V3). For V4 the raw event sign is returned unchanged."""
    topics = log.get("topics") or []
    if not topics:
        return None
    words = _words(log.get("data") or "0x")
    base = {"block": int(log.get("blockNumber") or "0x0", 16), "tx": log.get("transactionHash"), "index": int(log.get("logIndex", "0x0"), 16)}
    topic = topics[0].lower()
    if topic == TOPIC_V3 and len(words) >= 2:
        return {**base, "kind": "v3", "pool": log["address"].lower(), "amount0": _signed(words[0]), "amount1": _signed(words[1])}
    if topic == TOPIC_V2 and len(words) >= 4:
        a0in, a1in, a0out, a1out = (int(w, 16) for w in words[:4])
        return {**base, "kind": "v2", "pool": log["address"].lower(), "amount0": a0in - a0out, "amount1": a1in - a1out}
    if topic == TOPIC_V4 and len(words) >= 2 and len(topics) >= 2:
        return {**base, "kind": "v4", "pool": topics[1].lower(), "amount0": _signed(words[0]), "amount1": _signed(words[1])}
    return None


class ElysiumClient:
    def __init__(self, api_key: str | None, timeout_seconds: float = 20, client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns = client is None
        self._last_call = 0.0
        self._lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._owns:
            await self._client.aclose()

    # -- Elyscan (keyed, 5 requests a second) ---------------------------------------------------------------------------------
    async def _elyscan(self, path: str) -> Any:
        if not self.api_key:
            raise ElysiumError("ELYSCAN_API_KEY is not set")
        async with self._lock:  # 4 a second at most, under the 5/s limit
            wait = 0.25 - (time.monotonic() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()
        for attempt in range(3):
            try:
                response = await self._client.get(f"{ELYSCAN}/{path}", headers={"X-API-Key": self.api_key})
            except httpx.TransportError as exc:
                if attempt == 2:
                    raise ElysiumError(type(exc).__name__) from exc
                await asyncio.sleep(1 + attempt)
                continue
            if response.status_code == 429:
                await asyncio.sleep(float(response.headers.get("retry-after") or 2))
                continue
            try:
                payload = response.json()
            except ValueError as exc:
                raise ElysiumError(f"HTTP {response.status_code}, not JSON") from exc
            if str(payload.get("status")) != "1":
                raise ElysiumError(str(payload.get("result") or payload.get("message") or "NOTOK")[:120])
            return payload.get("result")
        raise ElysiumError("rate limited")

    async def status(self) -> dict[str, Any]:
        return await self._elyscan("status")

    async def token(self, address: str) -> dict[str, Any]:
        """name, symbol, decimals, totalSupply (raw), holders, type."""
        return await self._elyscan(f"token/{address}")

    async def address(self, address: str) -> dict[str, Any]:
        return await self._elyscan(f"address/{address}")

    # -- JSON-RPC ------------------------------------------------------------------------------------------------------------
    async def rpc(self, method: str, params: list[Any]) -> Any:
        for attempt in range(3):
            try:
                response = await self._client.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                body = response.json()
            except (httpx.TransportError, ValueError) as exc:
                if attempt == 2:
                    raise ElysiumError(f"rpc {method}: {type(exc).__name__}") from exc
                await asyncio.sleep(1 + attempt)
                continue
            if "error" in body:
                message = str((body["error"] or {}).get("message") or body["error"])
                if "too large" in message and "max 8000" in message:
                    raise TooManyResults(message)
                if response.status_code == 429 or "rate" in message.lower():
                    await asyncio.sleep(2 + attempt * 2)
                    continue
                raise ElysiumError(f"rpc {method}: {message[:160]}")
            return body.get("result")
        raise ElysiumError(f"rpc {method}: rate limited")

    async def head(self) -> int:
        return int(await self.rpc("eth_blockNumber", []), 16)

    async def block_time(self, number: int) -> int:
        block = await self.rpc("eth_getBlockByNumber", [hex(number), False])
        if not block:
            raise ElysiumError(f"block {number} not found")
        return int(block["timestamp"], 16)

    async def swap_logs(self, start: int, end: int, pools: list[str], pool_ids: list[str]) -> list[dict[str, Any]]:
        """Decoded swaps of the given V2/V3 pool contracts and V4 pool ids between two blocks (inclusive).
        Splits the window when the node says it holds too many events."""
        out: list[dict[str, Any]] = []

        async def window(a: int, b: int) -> None:
            queries = []
            if pools:
                queries.append({"fromBlock": hex(a), "toBlock": hex(b), "address": pools, "topics": [[TOPIC_V2, TOPIC_V3]]})
            if pool_ids:
                queries.append({"fromBlock": hex(a), "toBlock": hex(b), "topics": [TOPIC_V4, pool_ids]})
            try:
                for query in queries:
                    for log in await self.rpc("eth_getLogs", [query]) or []:
                        swap = decode_swap(log)
                        if swap is not None:
                            out.append(swap)
            except TooManyResults:
                if b - a < 10:
                    raise
                mid = (a + b) // 2
                await window(a, mid)
                await window(mid + 1, b)

        a = start
        while a <= end:
            b = min(end, a + MAX_LOG_RANGE - 1)
            before = len(out)
            try:
                await window(a, b)
            except TooManyResults:
                del out[before:]
                raise
            a = b + 1
        return out

    async def tx_senders(self, hashes: list[str]) -> dict[str, str]:
        """Wallet that signed each transaction (one batched request per 50 hashes)."""
        found: dict[str, str] = {}
        for i in range(0, len(hashes), 50):
            chunk = hashes[i:i + 50]
            batch = [{"jsonrpc": "2.0", "id": k, "method": "eth_getTransactionByHash", "params": [h]} for k, h in enumerate(chunk)]
            try:
                response = await self._client.post(RPC, json=batch)
                rows = response.json()
            except (httpx.TransportError, ValueError) as exc:
                LOGGER.debug("tx sender batch failed: %s", exc)
                continue
            for row in rows if isinstance(rows, list) else []:
                tx = row.get("result") if isinstance(row, dict) else None
                if tx and tx.get("from"):
                    found[tx["hash"].lower()] = tx["from"].lower()
        return found
