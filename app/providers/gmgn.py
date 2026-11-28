"""Async wrapper around the `gmgn-cli` command-line tool.

GMGN exposes its read-only market and wallet intelligence through a Node CLI
(`npm install -g gmgn-cli`) that prints JSON to stdout and authenticates with
the `GMGN_API_KEY` environment variable. This module never trades: it only
invokes the read-only data commands and normalizes their output.

The CLI's documented default rate limit is roughly 1 request per second, so
every invocation is spaced out behind a lock regardless of the caller.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.services import provider_health  # noqa: E402

LOGGER = logging.getLogger(__name__)

GMGN_PLATFORM = "gmgn"
# The documented data-crawling ceiling is ~1 request per second; stay under it.
MIN_REQUEST_SPACING_SECONDS = 1.05
INSTALL_COMMAND = ("npm", "install", "-g", "gmgn-cli")
# gmgn-cli is a .cmd shim on Windows; without this flag every invocation
# flashes a console window — the worker spawns it dozens of times per cycle.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


_RATE_FILE = Path(__file__).resolve().parents[2] / ".runtime" / "gmgn_rate.json"
MAX_QUEUE_WAIT_SECONDS = 25


def _shared_reserve(spacing: float) -> float:
    """Reserve the next request slot across ALL processes (API, worker, bot).

    Returns how long the caller must sleep. Raises GmgnProviderError when GMGN has told us
    to back off (ban) or the queue is too long, instead of piling more requests on top.
    State lives in a small JSON file guarded by an OS file lock.
    """
    import json

    _RATE_FILE.parent.mkdir(exist_ok=True)
    with open(_RATE_FILE, "a+") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            deadline = time.monotonic() + 5
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        return 0.0  # never block forever on the lock
                    time.sleep(0.02)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            try:
                state = json.loads(handle.read() or "{}")
            except ValueError:
                state = {}
            now = time.time()
            ban_until = float(state.get("ban_until", 0))
            if ban_until > now:
                raise GmgnProviderError(
                    f"GMGN rate limit active: wait {int(ban_until - now) + 1}s "
                    "(too many requests; the app pauses automatically)."
                )
            slot = max(now, float(state.get("last", 0)) + spacing)
            if slot - now > MAX_QUEUE_WAIT_SECONDS:
                raise GmgnProviderError("GMGN request queue is full; try again in a few seconds.")
            state["last"] = slot
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps(state))
            handle.flush()
            return slot - now
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _shared_ban(seconds: float) -> None:
    """Record a ban reported by GMGN so every process stops sending requests."""
    import json

    try:
        _RATE_FILE.parent.mkdir(exist_ok=True)
        with open(_RATE_FILE, "a+") as handle:
            handle.seek(0)
            try:
                state = json.loads(handle.read() or "{}")
            except ValueError:
                state = {}
            state["ban_until"] = max(float(state.get("ban_until", 0)), time.time() + seconds + 2)
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps(state))
    except OSError:
        pass


class GmgnProviderError(RuntimeError):
    """The gmgn-cli tool is missing, failed, or returned unreadable data."""


def _resolve_command(name: str) -> str:
    """Resolve a command name to its full path so Windows can exec .cmd shims."""
    if os.name != "nt":
        return name
    resolved = shutil.which(name)
    return resolved or name


async def _run_process(
    command: tuple[str, ...], timeout_seconds: float, env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    argv = (command[0], *command[1:]) if os.name != "nt" else (_resolve_command(command[0]), *command[1:])
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=NO_WINDOW,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise GmgnProviderError(f"`{command[0]}` timed out after {timeout_seconds:.0f}s") from None
    return (
        process.returncode if process.returncode is not None else -1,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


async def cli_available(command: str = "gmgn-cli") -> bool:
    """Whether the CLI binary can be found on PATH right now."""
    return shutil.which(command) is not None


async def install_cli(timeout_seconds: float = 300) -> None:
    """Download the CLI through npm. Idempotent, and quick once it is present."""
    if shutil.which("npm") is None:
        raise GmgnProviderError(
            "gmgn-cli is missing and npm was not found. Install Node.js from "
            "https://nodejs.org, or run `npm install -g gmgn-cli` manually."
        )
    returncode, stdout, stderr = await _run_process(INSTALL_COMMAND, timeout_seconds)
    tail = " ".join((stdout + " " + stderr).split())[-200:]
    if returncode != 0:
        raise GmgnProviderError(f"`npm install -g gmgn-cli` failed (exit {returncode}): {tail}")
    LOGGER.info("gmgn-cli installed through npm")


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (TypeError, ValueError, ArithmeticError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        number = _to_decimal(value)
        return int(number) if number is not None else None


def _to_float(value: Any) -> float | None:
    number = _to_decimal(value)
    return float(number) if number is not None else None


def _to_timestamp(value: Any) -> datetime | None:
    """CLI timestamps arrive as Unix seconds, milliseconds, or ISO strings."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"-?\d+(\.\d+)?", text):
            return _to_timestamp(float(text))
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e12:  # milliseconds
            seconds /= 1000
        if seconds <= 0:
            return None
        return datetime.fromtimestamp(seconds, tz=UTC)
    return None


class GmgnWalletStats(BaseModel):
    model_config = ConfigDict(extra="ignore")
    chain: str | None = None
    wallet: str | None = None
    realized_profit_usd: Decimal | None = None
    unrealized_profit_usd: Decimal | None = None
    total_profit_usd: Decimal | None = None
    win_rate: float | None = None
    pnl_multiplier: float | None = None
    buy_count: int | None = None
    sell_count: int | None = None
    total_spent_usd: Decimal | None = None
    period: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


def build_wallet_stats(chain: str, wallet: str, payload: Any, period: str | None = None) -> GmgnWalletStats:
    """Read one wallet's `portfolio stats` payload into the normalized shape.

    The CLI nests the numbers under period keys (e.g. `data["30d"]`) with
    several spellings per field, so this walks every known variant.
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        data = payload if isinstance(payload, dict) else {}
    data = data.get(wallet, data)  # batch responses are keyed by wallet
    if isinstance(data, dict) and period and isinstance(data.get(period), dict):
        data = data[period]

    def pick(*names: str) -> Any:
        for name in names:
            if isinstance(data, dict) and data.get(name) is not None:
                return data[name]
        return None

    return GmgnWalletStats(
        chain=chain,
        wallet=wallet,
        realized_profit_usd=_to_decimal(pick("realized_profit", "realizedProfit", "pnl", "realized_pnl")),
        unrealized_profit_usd=_to_decimal(pick("unrealized_profit", "unrealizedProfit")),
        total_profit_usd=_to_decimal(pick("total_profit", "totalProfit", "total_pnl")),
        win_rate=_to_float(pick("win_rate", "winRate", "winrate")),
        pnl_multiplier=_to_float(pick("pnl_multiplier", "pnlMultiplier", "multiplier", "pnl_ratio")),
        buy_count=_to_int(pick("buy", "buys", "buy_count", "buyCount")),
        sell_count=_to_int(pick("sell", "sells", "sell_count", "sellCount")),
        total_spent_usd=_to_decimal(pick("total_spent", "totalSpent", "spent", "cost")),
        period=period,
        raw=data if isinstance(data, dict) else {},
    )


def _check_args(args: tuple[str, ...]) -> None:
    """No user-supplied value may turn into a CLI option: a value that follows an option must not itself look
    like one (e.g. an "address" of ``--help`` or ``-x``). Negative numbers are fine."""
    for previous, value in zip(args, args[1:], strict=False):
        if previous.startswith("--") and value.startswith("-") and not re.fullmatch(r"-\d+(\.\d+)?", value):
            raise GmgnProviderError("Invalid argument for the data provider.")
        if "\x00" in value or "\n" in value:
            raise GmgnProviderError("Invalid argument for the data provider.")


class GmgnClient:
    """Invoke read-only gmgn-cli commands and return parsed JSON."""

    def __init__(
        self,
        command: str = "gmgn-cli",
        request_timeout_seconds: float = 60,
        min_spacing_seconds: float = MIN_REQUEST_SPACING_SECONDS,
        auto_install: bool = True,
        shared_limit: bool | None = None,
    ) -> None:
        # Share one request budget across processes (production default spacing only;
        # tests that pass a tiny spacing stay hermetic).
        self.shared_limit = (min_spacing_seconds >= MIN_REQUEST_SPACING_SECONDS) if shared_limit is None else shared_limit
        self.command = command
        self.request_timeout_seconds = request_timeout_seconds
        self.min_spacing_seconds = min_spacing_seconds
        self.auto_install = auto_install
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        self._install_attempted = False
        self.invocation_count = 0
        self.success_count = 0
        self.error_count = 0
        self.last_exit_code: int | None = None

    def request_metrics(self) -> dict[str, int | None]:
        return {
            "request_count": self.invocation_count,
            "success_count": self.success_count,
            "error_count": self.error_count,
            "last_exit_code": self.last_exit_code,
        }

    async def aclose(self) -> None:
        """Nothing long-lived to tear down; kept for provider symmetry."""

    async def _respect_rate_limit(self) -> None:
        async with self._lock:
            wait = self._last_call + self.min_spacing_seconds - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.monotonic()
        if self.shared_limit:
            wait = await asyncio.to_thread(_shared_reserve, self.min_spacing_seconds)
            if wait > 0:
                await asyncio.sleep(wait)

    async def _ensure_installed(self) -> None:
        if await cli_available(self.command):
            return
        if not self.auto_install:
            raise GmgnProviderError(
                f"`{self.command}` was not found on PATH. Install it with "
                "`npm install -g gmgn-cli` or set GMGN_CLI_COMMAND."
            )
        if self._install_attempted:
            raise GmgnProviderError(
                f"`{self.command}` is still missing after the automatic install. "
                "Install it with `npm install -g gmgn-cli` and check GMGN_CLI_COMMAND."
            )
        self._install_attempted = True
        LOGGER.info("gmgn-cli was not found. Installing it through npm; this happens once.")
        await install_cli()
        if not await cli_available(self.command):
            raise GmgnProviderError(
                f"`{self.command}` is still missing after the automatic install. "
                "Install it with `npm install -g gmgn-cli` and check GMGN_CLI_COMMAND."
            )

    async def raw(self, *args: str) -> Any:
        """Run one read-only CLI command with `--raw` and return parsed JSON; every call is recorded in the provider health."""
        _check_args(args)
        started = time.monotonic()
        try:
            result = await self._raw_impl(*args)
        except GmgnProviderError as exc:
            provider_health.record("gmgn", False, (time.monotonic() - started) * 1000, "RateLimit" if "rate limit" in str(exc).lower()
                                   else "ProviderError", rate_limited="rate limit" in str(exc).lower())
            raise
        provider_health.record("gmgn", True, (time.monotonic() - started) * 1000)
        return result

    async def _raw_impl(self, *args: str) -> Any:
        await self._ensure_installed()
        await self._respect_rate_limit()
        self.invocation_count += 1
        command = (self.command, *args, "--raw")
        env = dict(os.environ)
        key = _load_api_key()
        if key:
            env.setdefault("GMGN_API_KEY", key)  # a key in the project .env reaches the CLI too
        returncode, stdout, stderr = await _run_process(command, self.request_timeout_seconds, env)
        self.last_exit_code = returncode
        if returncode != 0:
            self.error_count += 1
            tail = " ".join(stderr.split())[-200:]
            ban = re.search(r"~(\d+)s remaining", stderr) or re.search(r"RATE_LIMIT_(?:BANNED|EXCEEDED)", stderr)
            if ban:
                seconds = float(ban.group(1)) if ban.groups() and ban.group(1) else 30.0
                _shared_ban(seconds)
                raise GmgnProviderError(
                    f"GMGN rate limit hit - pausing {int(seconds)}s. Lower SAFETY_LOOKUPS_PER_CYCLE or "
                    "GMGN_CHAINS, or upgrade your GMGN plan."
                )
            if "GMGN_API_KEY" in stderr or "api key" in stderr.lower() or "401" in stderr or "403" in stderr:
                raise GmgnProviderError(
                    "gmgn-cli rejected the request: set a valid GMGN_API_KEY "
                    "(free key at https://gmgn.ai/ai)."
                )
            raise GmgnProviderError(f"`gmgn-cli {' '.join(args)}` failed (exit {returncode}): {tail}")
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            self.error_count += 1
            raise GmgnProviderError(
                f"`gmgn-cli {' '.join(args)}` printed unreadable output: {exc}"
            ) from exc
        self.success_count += 1
        return payload

    # ---- market commands ----

    async def market_trending(
        self, chain: str = "sol", interval: str = "5m", limit: int = 30, **filters: Any
    ) -> list[dict]:
        args = ["market", "trending", "--chain", chain, "--interval", interval, "--limit", str(limit)]
        args.extend(self._range_flags(filters))
        payload = await self.raw(*args)
        rows = self._unwrap_list(payload)
        return [row for row in rows if isinstance(row, dict)]

    async def market_trenches(
        self, chain: str = "sol", types: tuple[str, ...] = ("new_creation", "near_completion", "completed"),
        launchpad: str | None = None, limit: int = 30,
    ) -> dict[str, list[dict]]:
        args = ["market", "trenches", "--chain", chain, "--limit", str(limit)]
        for kind in types:
            args.extend(["--type", kind])
        if launchpad:
            args.extend(["--launchpad-platform", launchpad])
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        buckets: dict[str, list[dict]] = {}
        mapping = {"new_creation": "new_creation", "near_completion": "pump", "completed": "completed"}
        for kind, key in mapping.items():
            value = data.get(key, [])
            buckets[kind] = [row for row in (value if isinstance(value, list) else []) if isinstance(row, dict)]
        return buckets

    async def market_hot_searches(self, interval: str = "5m", limit: int = 30) -> list[dict]:
        payload = await self.raw("market", "hot-searches", "--interval", interval, "--limit", str(limit))
        # The CLI returns a list of {interval, chain, tokens: [...]} blocks —
        # the searchable rows live under each block's `tokens` key, not at the
        # top level (that's why the Hot Searches tab used to show blank names).
        rows = self._unwrap_list(payload)
        if rows and all(isinstance(row, dict) and isinstance(row.get("tokens"), list) for row in rows):
            flat = []
            for block in rows:
                for token in block["tokens"]:
                    # Keep the block's chain: hot-searches mixes chains.
                    if isinstance(token, dict) and not token.get("chain") and block.get("chain"):
                        token = {**token, "chain": block["chain"]}
                    flat.append(token)
            rows = flat
        return [row for row in rows if isinstance(row, dict)]

    # ---- smart money / KOL tracking ----

    async def track_trades(
        self, kind: str, chain: str = "sol", limit: int = 100, side: str | None = None
    ) -> list[dict]:
        """Real-time trades of GMGN-tagged `smartmoney` or `kol` wallets."""
        if kind not in {"smartmoney", "kol"}:
            raise ValueError("kind must be 'smartmoney' or 'kol'")
        args = ["track", kind, "--chain", chain, "--limit", str(limit)]
        if side:
            args.extend(["--side", side])
        payload = await self.raw(*args)
        rows = payload.get("list") if isinstance(payload, dict) else None
        if rows is None:
            rows = self._unwrap_list(payload)
        return [row for row in rows if isinstance(row, dict)]

    async def track_smartmoney(self, chain: str = "sol", limit: int = 100, side: str | None = None) -> list[dict]:
        return await self.track_trades("smartmoney", chain, limit, side)

    async def track_kol(self, chain: str = "sol", limit: int = 100, side: str | None = None) -> list[dict]:
        return await self.track_trades("kol", chain, limit, side)

    async def market_kline(
        self, chain: str, address: str, resolution: str = "1m",
        since: int | None = None, until: int | None = None,
    ) -> list[dict]:
        args = ["market", "kline", "--chain", chain, "--address", address, "--resolution", resolution]
        if since:
            args += ["--from", str(int(since))]
        if until:
            args += ["--to", str(int(until))]
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("klines", data.get("list", [])) if isinstance(data, dict) else []
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    # ---- token commands ----

    async def token_info(self, chain: str, address: str) -> dict:
        payload = await self.raw("token", "info", "--chain", chain, "--address", address)
        return payload.get("data", payload) if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload

    async def token_security(self, chain: str, address: str) -> dict:
        payload = await self.raw("token", "security", "--chain", chain, "--address", address)
        return payload.get("data", payload) if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload

    async def token_pool(self, chain: str, address: str) -> dict:
        payload = await self.raw("token", "pool", "--chain", chain, "--address", address)
        return payload.get("data", payload) if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload

    async def token_holders(self, chain: str, address: str, limit: int = 100, tag: str | None = None) -> list[dict]:
        args = ["token", "holders", "--chain", chain, "--address", address, "--limit", str(limit)]
        if tag:
            args.extend(["--tag", tag])
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("holders", data.get("list", data)) if isinstance(data, dict) else data
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]

    async def token_traders(self, chain: str, address: str, limit: int = 100) -> list[dict]:
        payload = await self.raw(
            "token", "traders", "--chain", chain, "--address", address, "--limit", str(limit)
        )
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("traders", data.get("list", data)) if isinstance(data, dict) else data
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]

    # ---- portfolio commands ----

    async def portfolio_stats(self, chain: str, wallets: list[str], period: str = "30d") -> list[GmgnWalletStats]:
        """Batch-query wallet statistics. The CLI accepts repeatable --wallet flags."""
        if not wallets:
            return []
        args = ["portfolio", "stats", "--chain", chain, "--period", period]
        for wallet in wallets:
            args.extend(["--wallet", wallet])
        payload = await self.raw(*args)
        return [build_wallet_stats(chain, wallet, payload, period) for wallet in wallets]

    async def portfolio_holdings(self, chain: str, wallet: str, limit: int = 50) -> list[dict]:
        payload = await self.raw(
            "portfolio", "holdings", "--chain", chain, "--wallet", wallet, "--limit", str(limit)
        )
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("holdings", data.get("list", data)) if isinstance(data, dict) else data
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]

    async def portfolio_activity(
        self, chain: str, wallet: str, limit: int = 50, types: tuple[str, ...] = ("buy", "sell")
    ) -> list[dict]:
        args = ["portfolio", "activity", "--chain", chain, "--wallet", wallet, "--limit", str(limit)]
        for kind in types:
            args.extend(["--type", kind])
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("activity", data.get("activities", data.get("list", data))) if isinstance(data, dict) else data
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]

    # ---- wallet intelligence (paged / batch helpers) ----

    async def portfolio_profits(self, chain: str, wallets: list[str], period: str = "all") -> list[dict]:
        """Batch profit/loss for up to 100 wallets. Periods: 1d, 7d, 30d, all."""
        if not wallets:
            return []
        args = ["portfolio", "profits", "--chain", chain, "--period", period]
        for wallet in wallets[:100]:
            args.extend(["--wallet", wallet])
        payload = await self.raw(*args)
        rows = payload.get("list") if isinstance(payload, dict) else None
        if rows is None:
            rows = self._unwrap_list(payload)
        return [row for row in rows if isinstance(row, dict)]

    async def portfolio_stats_one(self, chain: str, wallet: str, period: str = "30d") -> dict:
        """Trading statistics of ONE wallet (a multi-wallet call only answers for one of them)."""
        payload = await self.raw("portfolio", "stats", "--chain", chain, "--wallet", wallet, "--period", period)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        return data if isinstance(data, dict) else {}

    async def portfolio_activity_page(
        self, chain: str, wallet: str, cursor: str | None = None, limit: int = 50,
        types: tuple[str, ...] = ("buy", "sell", "transferIn", "transferOut"),
    ) -> tuple[list[dict], str | None]:
        """One page (about 20 rows, newest first) of wallet activity and the cursor of the next, older page."""
        args = ["portfolio", "activity", "--chain", chain, "--wallet", wallet, "--limit", str(limit)]
        for kind in types:
            args.extend(["--type", kind])
        if cursor:
            args.extend(["--cursor", cursor])
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("activities") or data.get("activity") or data.get("list") or []
        nxt = data.get("next") or data.get("cursor") or data.get("next_page_token") or None
        return [r for r in rows if isinstance(r, dict)], (str(nxt) if nxt else None)

    async def portfolio_holdings_page(
        self, chain: str, wallet: str, cursor: str | None = None, limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        args = ["portfolio", "holdings", "--chain", chain, "--wallet", wallet, "--limit", str(limit),
                "--hide-airdrop", "false"]
        if cursor:
            args.extend(["--cursor", cursor])
        payload = await self.raw(*args)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("list") or data.get("holdings") or []
        nxt = data.get("next") or data.get("cursor") or None
        return [r for r in rows if isinstance(r, dict)], (str(nxt) if nxt else None)

    async def portfolio_created_tokens(self, chain: str, wallet: str) -> list[dict]:
        payload = await self.raw("portfolio", "created-tokens", "--chain", chain, "--wallet", wallet)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        rows = data.get("tokens", data.get("created_tokens", data.get("list", data))) if isinstance(data, dict) else data
        return [row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)]

    async def portfolio_token_balance(self, chain: str, wallet: str, token: str) -> dict:
        payload = await self.raw(
            "portfolio", "token-balance", "--chain", chain, "--wallet", wallet, "--token", token
        )
        return payload.get("data", payload) if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload

    # ---- helpers ----

    @staticmethod
    def _unwrap_list(payload: Any) -> list:
        """CLI list endpoints wrap rows under `data`, `data.list`, or `rank`."""
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            return []
        for key in ("data", "rank", "list", "tokens", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                for inner in ("list", "rank", "tokens", "rows"):
                    if isinstance(value.get(inner), list):
                        return value[inner]
        return []

    @staticmethod
    def _range_flags(filters: dict[str, Any]) -> list[str]:
        """Turn {min_marketcap: 1000} into ["--min-marketcap", "1000"]."""
        flags: list[str] = []
        for key, value in filters.items():
            if value is None:
                continue
            flags.extend([f"--{key.replace('_', '-')}", str(value)])
        return flags


_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _api_key_present() -> bool:
    """Whether a GMGN API key is configured (process env or project .env)."""
    return bool(_load_api_key())


def _load_api_key() -> str | None:
    """The GMGN key from the process environment or the project .env (never logged)."""
    if os.environ.get("GMGN_API_KEY"):
        return os.environ["GMGN_API_KEY"]
    env_file = _ENV_FILE
    if not env_file.exists():
        return None
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = raw.partition("=")
            if key.strip() == "GMGN_API_KEY" and value.strip():
                return value.strip().strip("\"'")
    except OSError:
        return None
    return None


def describe_setup(command: str = "gmgn-cli") -> dict[str, Any]:
    """Cheap synchronous status probe for /gmgn/status and the launcher."""
    return {
        "cli_command": command,
        "cli_found": shutil.which(command) is not None,
        "api_key_set": _api_key_present(),
        "supported_chains": ["sol", "bsc", "base", "eth", "robinhood", "arc", "stable"],
    }


if __name__ == "__main__":  # manual smoke test: python -m app.providers.gmgn
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)

    async def _smoke() -> None:
        client = GmgnClient()
        print(describe_setup(client.command))
        if not await cli_available(client.command):
            print("gmgn-cli is not installed yet; it installs on first use.")
            return
        rows = await client.market_trending("sol", "5m", limit=3)
        print(json.dumps(rows, indent=2)[:2000])
        await client.aclose()

    asyncio.run(_smoke())
