"""Logged-in fomo.family profile reader for the user's own account.

This provider renders `https://fomo.family/profile/{handle}` inside a persistent
Chromium profile the way a signed-in user reads it. It exists for a person
looking at trader pages they are entitled to see with their own account; it is
off by default (`FOMO_SITE_ENABLED=false`) and never runs inside the default
crawl pipeline. Google credentials, when configured, stay in `.env` and are
never logged or stored anywhere else — the browser session directory keeps the
cookies so the password flow is needed only when the session expires.

The scraped surface matches what the site showed during interactive use:

- profile header (followers, trades, avg hold, cash, PnL),
- the Open positions table (token, size, value, percentage),
- the Closed positions table, paginated, one page at a time,
- the recent swaps feed (buy/sell with USD amounts).
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.providers.base import BaseProvider
from app.schemas.trader import NormalizedBalance, NormalizedTrade, NormalizedTrader

LOGGER = logging.getLogger(__name__)

SITE_PLATFORM = "fomo-site"
PROFILE_URL_TEMPLATE = "https://fomo.family/profile/{handle}"

MULTIPLIERS = {
    "K": Decimal(1_000),
    "M": Decimal(1_000_000),
    "B": Decimal(1_000_000_000),
    "T": Decimal(1_000_000_000_000),
}
AMOUNT_PATTERN = re.compile(
    r"^(?P<sign>[+-])?\$?\s*(?P<digits>\d+(?:\.\d+)?)\s*(?P<suffix>[KMBT])?$",
    re.IGNORECASE,
)
DURATION_PATTERN = re.compile(
    r"^\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>s|sec|second|seconds|m|min|mins|minutes|h|hr|hrs|hours|d|day|days|w|week|weeks|mo|month|months)\b",
    re.IGNORECASE,
)
UNIT_SECONDS = {
    "s": 1, "sec": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
    "mo": 2592000, "month": 2592000, "months": 2592000,
}
SWAP_ROW_PATTERN = re.compile(r"^(?P<token>\S+)\s+(?P<action>Buy|Sell)\s+\$?(?P<amount>[\d,.]+)$", re.IGNORECASE)
PAGE_LABEL_PATTERN = re.compile(r"Page\s+(\d+)", re.IGNORECASE)


class FomoSiteProviderError(RuntimeError):
    """The logged-in profile page could not be reached or read."""


def parse_amount(value: str | None) -> Decimal | None:
    """Read a rendered money/count string such as `$364,768.60`, `-$47.82`, `18.7M`."""
    if value is None:
        return None
    text = " ".join(str(value).split()).replace(",", "")
    if not text:
        return None
    match = AMOUNT_PATTERN.match(text)
    if not match:
        return None
    try:
        amount = Decimal(match.group("digits"))
    except InvalidOperation:
        return None
    suffix = match.group("suffix")
    if suffix:
        amount *= MULTIPLIERS[suffix.upper()]
    return -amount if match.group("sign") == "-" else amount


def parse_duration_seconds(value: str | None) -> int | None:
    """Read a rendered holding time such as `6h`, `3d`, `1w`, `19h 16m`, `0mo`."""
    if not value:
        return None
    total = 0
    matched = False
    index = 0
    while True:
        match = DURATION_PATTERN.match(str(value)[index:])
        if not match:
            break
        matched = True
        unit = match.group("unit").lower()
        total += int(Decimal(match.group("value")) * UNIT_SECONDS.get(unit, 0))
        index += match.end()
    return total if matched and total >= 0 else None


def build_trader(
    handle: str,
    stats: dict[str, Any],
    captured_at: datetime,
) -> NormalizedTrader:
    """Profile header stats plus wallet-less identity for the fomo-site platform."""
    return NormalizedTrader(
        platform=SITE_PLATFORM,
        platform_trader_id=handle,
        username=handle,
        display_name=str(stats.get("displayName") or handle),
        profile_url=PROFILE_URL_TEMPLATE.format(handle=handle),
        rank=stats.get("rank"),
        pnl=stats.get("pnl"),
        volume=stats.get("volume"),
        follower_count=stats.get("followers"),
        total_trades=stats.get("trades"),
        captured_at=captured_at,
    )


def build_open_position(row: dict[str, Any], captured_at: datetime) -> tuple[NormalizedBalance, NormalizedTrade] | None:
    """One Open row with value, signed PnL, and quantity.

    The site's open-row '+$X' figure is TOTAL PnL for the position: profit
    already realized through partial sells plus the unrealized remainder
    (verified against api.fomoapi.io: CTO row +$21.96 = $20.18 realized +
    $1.78 unrealized). It is stored in realized_pnl_usd as 'realized so far
    is unknown, total is known' only if no split is available; the provider's
    `apply_pnl_split` replaces it once the API supplies the split.
    """
    symbol = str(row.get("symbol") or "").strip().lstrip("$")
    if not symbol:
        return None
    value_usd = parse_amount(row.get("valueText"))
    quantity = parse_amount(row.get("amountText"))
    total_pnl = parse_amount(row.get("pnlText"))
    entry_price = parse_amount(row.get("entryPriceText"))
    balance = NormalizedBalance(
        platform=SITE_PLATFORM,
        trader_platform_id=row.get("handle") or "",
        token_symbol=symbol,
        token_address=row.get("tokenAddress") or None,
        chain=row.get("chain") or None,
        amount=quantity,
        value_usd=value_usd if value_usd is not None and value_usd >= 0 else None,
        captured_at=captured_at,
    )
    trade = NormalizedTrade(
        platform=SITE_PLATFORM,
        trader_platform_id=row.get("handle") or "",
        token_symbol=symbol,
        token_address=row.get("tokenAddress") or None,
        chain=row.get("chain") or None,
        side="buy",
        status="open",
        quantity=quantity,
        size_usd=value_usd if value_usd is not None and value_usd >= 0 else None,
        price=entry_price,
        realized_pnl_usd=total_pnl,
        captured_at=captured_at,
    )
    return balance, trade


def build_closed_position(row: dict[str, Any], captured_at: datetime) -> NormalizedTrade | None:
    """One Closed row like `FOLD $1,404.30 invested • 1w - $47.82 ▼ 3.41%`."""
    symbol = str(row.get("symbol") or "").strip().lstrip("$")
    if not symbol:
        return None
    invested = parse_amount(row.get("investedText"))
    realized = parse_amount(row.get("pnlText"))
    if realized is None:
        pct = parse_amount(row.get("pctText"))
        if invested is not None and pct is not None:
            realized = invested * pct / Decimal(100)
    trade = NormalizedTrade(
        platform=SITE_PLATFORM,
        trader_platform_id=row.get("handle") or "",
        token_symbol=symbol,
        token_address=row.get("tokenAddress") or None,
        chain=row.get("chain") or None,
        side="buy",
        status="closed",
        size_usd=invested if invested is not None and invested >= 0 else None,
        realized_pnl_usd=realized,
        holding_duration_seconds=parse_duration_seconds(row.get("durationText")),
        captured_at=captured_at,
    )
    return trade


def build_swap(row: dict[str, Any], captured_at: datetime) -> NormalizedTrade | None:
    """One swaps-feed row like `BUN Buy $7,251.53` or `4Stock Sell $39,823.84`."""
    text = " ".join(str(row.get("text") or "").split())
    match = SWAP_ROW_PATTERN.match(text)
    if not match:
        return None
    amount = parse_amount(match.group("amount"))
    return NormalizedTrade(
        platform=SITE_PLATFORM,
        trader_platform_id=row.get("handle") or "",
        token_symbol=match.group("token").upper(),
        chain=row.get("chain") or None,
        side=match.group("action").lower(),
        status="swap",
        size_usd=amount if amount is not None and amount >= 0 else None,
        captured_at=captured_at,
    )


@dataclass
class ProfileReport:
    """Everything one profile read produced, ready for persistence and display."""

    handle: str
    captured_at: datetime
    stats: dict[str, Any] = field(default_factory=dict)
    open_positions: list[tuple[NormalizedBalance, NormalizedTrade]] = field(default_factory=list)
    closed_trades: list[NormalizedTrade] = field(default_factory=list)
    swaps: list[NormalizedTrade] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        closed = self.closed_trades
        wins = [t for t in closed if (t.realized_pnl_usd or Decimal(0)) > 0]
        losses = [t for t in closed if (t.realized_pnl_usd or Decimal(0)) <= 0]
        realized = sum((t.realized_pnl_usd or Decimal(0) for t in closed), Decimal(0))
        unrealized = sum((t.unrealized_pnl_usd or Decimal(0) for _, t in self.open_positions), Decimal(0))
        invested = sum((t.size_usd or Decimal(0) for t in closed), Decimal(0))
        # Net worth = live value of every open position + the wallet's cash.
        open_value = sum((b.value_usd or Decimal(0) for b, _ in self.open_positions), Decimal(0))
        cash = self.stats.get("cash") or Decimal(0)
        net_worth = open_value + cash
        return {
            "handle": self.handle,
            "capturedAt": self.captured_at.isoformat(),
            "displayName": self.stats.get("displayName"),
            "followers": self.stats.get("followers"),
            "totalTrades": self.stats.get("trades"),
            "avgHoldText": self.stats.get("avgHoldText"),
            "cashUsd": str(self.stats.get("cash")) if self.stats.get("cash") is not None else None,
            "openValueUsd": str(open_value),
            "netWorthUsd": str(net_worth),
            "openPositions": self.stats.get("panelPositions") if self.stats.get("panelPositions") is not None else len(self.open_positions),
            "closedPositions": len(closed),
            "closedScrapedPages": self.stats.get("closedScrapedPages"),
            "wins": len(wins),
            "losses": len(losses),
            "winRatePct": round(100 * len(wins) / len(closed), 2) if closed else None,
            "realizedPnlUsd": str(realized),
            "investedUsd": str(invested),
            "unrealizedPnlUsd": str(unrealized),
            "topWins": [
                {"token": t.token_symbol, "pnl": str(t.realized_pnl_usd)}
                for t in sorted(wins, key=lambda t: t.realized_pnl_usd or Decimal(0), reverse=True)[:5]
            ],
            "topLosses": [
                {"token": t.token_symbol, "pnl": str(t.realized_pnl_usd)}
                for t in sorted(losses, key=lambda t: t.realized_pnl_usd or Decimal(0))[:5]
            ],
            "swapsCaptured": len(self.swaps),
            "tokens": self.token_breakdown(),
        }

    def token_breakdown(self) -> list[dict[str, Any]]:
        """Per-token rollup over everything scraped: buy/sell counts, USD per
        side, realized and unrealized PnL, and the raw swap list.

        Buy/sell counts come from the swaps feed (the site lists roughly the
        last 25 swaps); realized PnL comes from the Closed positions; open
        value and unrealized PnL come from the Open positions.
        """
        tokens: dict[str, dict[str, Any]] = {}

        def bucket(symbol: str | None) -> dict[str, Any]:
            name = (symbol or "UNKNOWN").upper()
            return tokens.setdefault(name, {
                "token": name,
                "buys": 0,
                "sells": 0,
                "positions": 0,
                "boughtUsd": Decimal(0),
                "soldUsd": Decimal(0),
                "realizedPnlUsd": Decimal(0),
                "unrealizedPnlUsd": Decimal(0),
                "totalPnlUsd": Decimal(0),
                "openValueUsd": Decimal(0),
                "is_open": False,
                "is_closed": False,
                "closedCount": 0,
                "swaps": [],
            })

        for trade in self.swaps:
            row = bucket(trade.token_symbol)
            if trade.side == "buy":
                row["buys"] += 1
                row["boughtUsd"] += trade.size_usd or Decimal(0)
            elif trade.side == "sell":
                row["sells"] += 1
                row["soldUsd"] += trade.size_usd or Decimal(0)
            row["swaps"].append({
                "side": trade.side,
                "amountUsd": str(trade.size_usd) if trade.size_usd is not None else None,
            })

        for trade in self.closed_trades:
            row = bucket(trade.token_symbol)
            row["realizedPnlUsd"] += trade.realized_pnl_usd or Decimal(0)
            row["is_closed"] = True
            row["closedCount"] += 1

        for _balance, trade in self.open_positions:
            row = bucket(trade.token_symbol)
            # After apply_pnl_split() the open trade carries realized +
            # unrealized separately; without the split, realized_pnl_usd holds
            # the site's TOTAL position PnL and unrealized stays None.
            if trade.unrealized_pnl_usd is not None:
                row["realizedPnlUsd"] += trade.realized_pnl_usd or Decimal(0)
                row["unrealizedPnlUsd"] += trade.unrealized_pnl_usd or Decimal(0)
            else:
                row["totalPnlUsd"] += trade.realized_pnl_usd or Decimal(0)
            row["openValueUsd"] += trade.size_usd or Decimal(0)
            row["is_open"] = True

        # Full-history flows from api.fomoapi.io override the recent-only swap
        # feed: Bought$/Sold$ per token from position entry/exit notionals,
        # and position counts (each API row is one entry→exit round trip).
        api_counts = self.stats.get("apiSwapCounts") or {}
        api_flows = self.stats.get("apiFlows") or {}
        for symbol, flow in api_flows.items():
            row = bucket(symbol)
            row["boughtUsd"] = flow["boughtUsd"]
            row["soldUsd"] = flow["soldUsd"]
            row["positions"] = flow.get("positions", 0)
            counts = api_counts.get(symbol)
            if counts:
                row["buys"] = counts.get("buys", row["buys"])
                row["sells"] = counts.get("sells", row["sells"])
        for symbol, counts in api_counts.items():
            row = bucket(symbol)
            if symbol not in api_flows:
                row["buys"] = counts.get("buys", row["buys"])
                row["sells"] = counts.get("sells", row["sells"])

        ordered = sorted(
            tokens.values(),
            key=lambda row: (row["realizedPnlUsd"] + row["unrealizedPnlUsd"] + row["totalPnlUsd"]),
            reverse=True,
        )
        for row in ordered:
            for key in ("boughtUsd", "soldUsd", "realizedPnlUsd", "unrealizedPnlUsd",
                        "openValueUsd", "totalPnlUsd"):
                row[key] = str(row[key])
        return ordered

    def apply_pnl_split(self, splits: dict[str, tuple[Decimal, Decimal]]) -> None:
        """Split each open position's TOTAL PnL into realized + unrealized using
        per-token (realized, unrealized) figures from api.fomoapi.io."""
        for _balance, trade in self.open_positions:
            split = splits.get((trade.token_symbol or "").upper())
            if split is None:
                continue
            realized, unrealized = split
            trade.realized_pnl_usd = realized
            trade.unrealized_pnl_usd = unrealized

    def csv_rows(self) -> list[dict[str, Any]]:
        """Flat rows for CSV export: every position with its PnL columns."""
        rows: list[dict[str, Any]] = []
        for balance, trade in self.open_positions:
            rows.append({
                "status": "open",
                "token": balance.token_symbol,
                "chain": balance.chain,
                "quantity": str(balance.amount) if balance.amount is not None else "",
                "investedUsd": "",
                "valueUsd": str(balance.value_usd) if balance.value_usd is not None else "",
                "realizedPnlUsd": str(trade.realized_pnl_usd) if trade.realized_pnl_usd is not None else "",
                "unrealizedPnlUsd": str(trade.unrealized_pnl_usd) if trade.unrealized_pnl_usd is not None else "",
                "holdingSeconds": "",
            })
        for trade in self.closed_trades:
            rows.append({
                "status": "closed",
                "token": trade.token_symbol,
                "chain": trade.chain,
                "quantity": "",
                "investedUsd": str(trade.size_usd) if trade.size_usd is not None else "",
                "valueUsd": "",
                "realizedPnlUsd": str(trade.realized_pnl_usd) if trade.realized_pnl_usd is not None else "",
                "unrealizedPnlUsd": "",
                "holdingSeconds": str(trade.holding_duration_seconds) if trade.holding_duration_seconds is not None else "",
            })
        return rows


# Reads the Open/Closed position rows of the profile page. The row structure is
# a button whose accessible text concatenates token, amounts, and percentage.
POSITION_ROWS_SCRIPT = """
() => Array.from(document.querySelectorAll('button')).map(b => b.textContent).filter(Boolean)
"""

BODY_TEXT_SCRIPT = "() => document.body ? document.body.innerText : ''"

SWAP_ROWS_SCRIPT = """
() => Array.from(document.querySelectorAll('button')).map(b => b.textContent).filter(Boolean)
"""

PAGE_LABEL_SCRIPT = """
() => Array.from(document.querySelectorAll('button'))
  .map(b => b.textContent)
  .filter(t => t && /Page\\s+\\d+/.test(t))
"""


def parse_position_row(text: str) -> dict[str, Any] | None:
    """Parse one Open position button text (logged-in layout).

    Shape: `...$0.000516$460,340.3418.7M ORBIO$460,340.34▲4,669.77%+$460,383.58▲4,669.77%`
    The final segment is `(qty SYMBOL)(value)(arrow pct)(sign $pnl)(arrow pct)`.
    """
    match = re.search(
        r"\$(?P<entry>[\d.,]+)\$(?P<value>[\d,]+\.\d{2})(?P<qty>[\d.]+[KMBT]?)\s?(?P<symbol>[A-Za-z0-9][A-Z0-9$?.]{0,15})\$(?P<value2>[\d,]+\.\d{2})[▲▼](?P<pct>-?[\d.,]+)%(?P<sign>[+-])\$(?P<pnl>[\d.,]+)",
        text,
    )
    if not match:
        return None
    signed_pnl = f"{'-' if match.group('sign') == '-' else ''}${match.group('pnl')}"
    return {
        "symbol": match.group("symbol"),
        "amountText": match.group("qty"),
        "entryPriceText": f"${match.group('entry')}",
        "valueText": f"${match.group('value2')}",
        "pctText": match.group("pct"),
        "pnlText": signed_pnl,
    }


def parse_closed_row(text: str) -> dict[str, Any] | None:
    """Parse one Closed position button text (logged-in layout).

    Shape: `FOLD$1,404.30 invested • 1w$0.0823Avg entry$0.0795Avg exit-$47.82▼3.41%`
    """
    match = re.match(
        r"^(?P<symbol>[A-Za-z0-9][A-Za-z0-9$?.]*)\$(?P<invested>[\d,]+\.\d{2})\s*invested\s*•\s*(?P<duration>[\dhmswdoyr ]+?)\$(?P<entry>[\d.,]+)Avg entry\$(?P<exit>[\d.,]+)Avg exit(?P<sign>[-+])\$(?P<pnl>[\d.,]+)",
        " ".join(text.split()),
    )
    if not match:
        return None
    sign = "-" if match.group("sign") == "-" else ""
    return {
        "symbol": match.group("symbol"),
        "investedText": f"${match.group('invested')}",
        "durationText": match.group("duration").strip(),
        "entryPriceText": f"${match.group('entry')}",
        "exitPriceText": f"${match.group('exit')}",
        "pnlText": f"{sign}${match.group('pnl')}",
    }


def parse_swap_row(text: str) -> dict[str, Any] | None:
    """Parse one swaps-feed row (logged-in layout adds the market cap and age).

    Shape: `BUNBuy$7,251.53$32.6M MC2h` -> keep the leading `BUN Buy $7,251.53`.
    The token may start with a digit (`4StockSell...`), and the amount is
    followed by the entry market cap (`$32.6M MC`) and age (`2h`).
    """
    match = re.match(
        r"^(?P<token>[A-Za-z0-9][A-Za-z0-9$?.]*?)(?P<action>Buy|Sell)\$(?P<amount>[\d,]+\.\d{2})\$",
        " ".join(text.split()),
    )
    if not match:
        return None
    return {"text": f"{match.group('token')} {match.group('action')} ${match.group('amount')}"}


def parse_profile_stats(texts: list[str]) -> dict[str, Any]:
    """Read follower/trade/hold counters from the profile header block."""
    stats: dict[str, Any] = {}
    for text in texts:
        compact = " ".join(text.split())
        follower = re.search(r"([\d,.]+)\s+Followers", compact)
        if follower:
            amount = parse_amount(follower.group(1))
            if amount is not None:
                stats["followers"] = int(amount)
        trade = re.search(r"([\d,.]+[KMBT]?)\s+trades", compact, re.IGNORECASE)
        if trade:
            amount = parse_amount(trade.group(1))
            if amount is not None:
                stats["trades"] = int(amount)
        hold = re.match(r"^([\dhmswdoyr ]+?)\s+avg\.?\s*hold$", compact, re.IGNORECASE)
        if hold:
            stats["avgHoldText"] = hold.group(1).strip()
    return stats


def parse_page_stats(body_text: str) -> dict[str, Any]:
    """Read the profile header counters from the page's full text.

    The header (followers, trades, avg hold), the Positions panel count, and
    Total cash are plain text nodes, not buttons, so they never appear in the
    button-text collection used for rows.
    """
    stats: dict[str, Any] = {}
    followers = re.search(r"([\d,.]+)\s+Followers", body_text)
    if followers:
        amount = parse_amount(followers.group(1))
        if amount is not None:
            stats["followers"] = int(amount)
    trades = re.search(r"([\d,.]+[KMBT]?)\s+trades", body_text, re.IGNORECASE)
    if trades:
        amount = parse_amount(trades.group(1))
        if amount is not None:
            stats["trades"] = int(amount)
    hold = re.search(r"([\dhmswdoyr ]+?)\s+avg\.?\s*hold", body_text)
    if hold:
        stats["avgHoldText"] = " ".join(hold.group(1).split())
    positions = re.search(r"Positions(\d+)", body_text)
    if positions:
        stats["panelPositions"] = int(positions.group(1))
    cash = re.search(r"Total cash\s*\$([\d,.]+)", body_text)
    if cash:
        stats["cash"] = parse_amount(f"${cash.group(1)}")
    return stats


class FomoSiteProvider(BaseProvider):
    """Read fomo.family profile pages with the user's own logged-in browser session."""

    name = SITE_PLATFORM

    def __init__(
        self,
        base_url: str = "https://fomo.family",
        google_email: str | None = None,
        google_password: str | None = None,
        storage_dir: str = ".fomo-site-session",
        headless: bool = True,
        executable_path: str | None = None,
        render_timeout_seconds: float = 45,
        request_delay_seconds: float = 5,
        cache_seconds: int = 300,
        max_pages: int = 100,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.google_email = google_email
        self.google_password = google_password
        self.storage_dir = storage_dir
        self.headless = headless
        self.executable_path = executable_path or None
        self.render_timeout_seconds = render_timeout_seconds
        self.request_delay_seconds = request_delay_seconds
        self.cache_seconds = cache_seconds
        self.max_pages = max_pages
        self._lock = asyncio.Lock()
        self._context: Any = None
        self._playwright: Any = None
        self._cache: dict[str, ProfileReport] = {}
        self._cached_at: dict[str, float] = {}
        self._last_request = 0.0
        self.read_count = 0
        self.success_count = 0
        self.error_count = 0
        self.login_performed = 0

    def capabilities(self) -> dict[str, bool]:
        return {
            "leaderboard": False,
            "user_profile": True,
            "trades": True,
            "balances": True,
            "alerts": False,
            "realtime": False,
        }

    def request_metrics(self) -> dict[str, int | None]:
        return {
            "request_count": self.read_count,
            "success_count": self.success_count,
            "error_count": self.error_count,
            "last_status_code": None,
            "login_performed": self.login_performed,
        }

    @property
    def session_ready(self) -> bool:
        """A directory with cookies exists from an earlier login."""
        try:
            import os
            return os.path.isdir(self.storage_dir) and any(
                name.endswith(".json") for name in os.listdir(self.storage_dir)
            )
        except OSError:
            return False

    async def _throttle(self) -> None:
        wait = self.request_delay_seconds - (time.monotonic() - self._last_request)
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()

    async def _start_context(self) -> Any:
        if self._context is not None:
            return self._context
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise FomoSiteProviderError("Playwright is not installed") from exc
        self._playwright = await async_playwright().start()
        # Both the Google sign-in and the fomo app itself (privy session
        # hydration) render nothing in headless Chromium — the page stays a
        # blank shell. The browser therefore always runs headed, but with the
        # window pushed to -32000,-32000: the taskbar never shows it and the
        # work happens off-screen while still passing the anti-headless checks.
        login_headless = False
        try:
            self._context = await self._playwright.chromium.launch_persistent_context(
                self.storage_dir,
                headless=login_headless,
                executable_path=self.executable_path,
                viewport={"width": 1440, "height": 1400},
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--window-position=-32000,-32000",
                ],
            )
        except Exception as exc:
            await self._stop_playwright()
            # The persistent build differs from the plain chromium the crawl
            # uses; fall back to the crawl launcher's auto-install message.
            raise FomoSiteProviderError(
                f"Could not start Chromium for the logged-in session ({type(exc).__name__}). "
                "Run `playwright install chromium` or set BROWSER_EXECUTABLE_PATH in .env."
            ) from exc
        return self._context

    async def _stop_playwright(self) -> None:
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                LOGGER.debug("Playwright driver was already stopped")
            self._playwright = None

    async def aclose(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                LOGGER.debug("Session browser was already closed")
            self._context = None
        await self._stop_playwright()

    # ------------------------------------------------------------------ login

    async def _is_logged_in(self, page: Any) -> bool:
        """The header shows a cash balance instead of a Login button once signed in."""
        try:
            await page.goto(self.base_url, wait_until="domcontentloaded", timeout=self._timeout_ms())
        except Exception:
            return False
        try:
            await page.wait_for_selector("button:has-text('Login')", timeout=4000)
            return False
        except Exception:
            return True

    async def _ensure_logged_in(self, page: Any, profile_url: str) -> None:
        """Login state is checked on the home page; afterwards the profile page
        is loaded again so the reads happen against the signed-in view."""
        if not await self._is_logged_in(page):
            await self._google_login(page)
            for _ in range(6):
                await page.wait_for_timeout(2000)
                if await self._is_logged_in(page):
                    break
            else:
                raise FomoSiteProviderError(
                    "Login did not complete. Run once with FOMO_SITE_HEADLESS=false and sign "
                    "in by hand (CAPTCHA / 2FA); the saved session is then reused automatically."
                )
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=self._timeout_ms())
        await page.wait_for_timeout(4000)

    async def _google_login(self, page: Any) -> None:
        """Run the Google OAuth flow the site offers on its login dialog."""
        if not self.google_email or not self.google_password:
            raise FomoSiteProviderError(
                "fomo.family requires a signed-in session. Set FOMO_SITE_GOOGLE_EMAIL and "
                "FOMO_SITE_GOOGLE_PASSWORD in .env, or log in once manually with "
                "FOMO_SITE_HEADLESS=false so the session is saved."
            )
        timeout = self._timeout_ms()
        self.login_performed += 1
        try:
            login_button = page.locator("button:has-text('Login')").first
            await login_button.click(timeout=timeout)
            google_button = page.locator("button:has-text('Continue with Google')").first
            await google_button.click(timeout=timeout)
        except Exception as exc:
            raise FomoSiteProviderError(
                f"The login dialog could not be opened ({type(exc).__name__})"
            ) from exc

        try:
            # Google renders the identifier box as type=text named identifier,
            # not always type=email, and can take several seconds to hydrate.
            # A saved Google session skips the identifier step and lands on the
            # account chooser instead, so both entries are supported.
            email_field = page.locator("#identifierId, input[type='email']").first
            chooser = page.locator("button:has-text('@gmail.com'), div[data-email$='@gmail.com']").first
            await email_field.or_(chooser).first.wait_for(timeout=timeout)
            if await email_field.count():
                await email_field.fill(self.google_email)
                await page.locator("button:has-text('Next'), #identifierNext").first.click(timeout=timeout)
            else:
                account_row = page.locator(f"div[data-email='{self.google_email}']").first
                if not await account_row.count():
                    account_row = page.locator(f"button:has-text('{self.google_email}')").first
                await account_row.click(timeout=timeout)
            password_field = page.locator("input[type='password']:not([name='hiddenPassword'])").first
            await password_field.wait_for(timeout=timeout)
            await password_field.fill(self.google_password)
            await page.keyboard.press("Enter")
        except Exception as exc:
            raise FomoSiteProviderError(
                "Google sign-in did not reach the password step. This usually means the "
                "account needs a CAPTCHA or two-factor check: run once with "
                "FOMO_SITE_HEADLESS=false and complete it by hand; the saved session is reused."
            ) from exc

        try:
            allow_button = page.locator("button:has-text('Allow')").first
            await allow_button.wait_for(timeout=timeout)
            await allow_button.click(timeout=timeout)
        except Exception:
            LOGGER.info("No Google consent screen appeared; continuing")

    def _timeout_ms(self) -> int:
        return int(self.render_timeout_seconds * 1000)

    # ----------------------------------------------------------------- scrape

    def _positions_toggle(self, page: Any, label: str):
        """The Open/Closed toggle is a pair of bare DIVs, not buttons."""
        return page.locator(f"div:text-is('{label}')")

    async def _click_closed_tab(self, page: Any) -> None:
        """Switch the positions panel from Open to Closed; the profile shows Closed by default."""
        toggle = self._positions_toggle(page, "Closed")
        count = await toggle.count()
        if count == 0:
            raise FomoSiteProviderError("The profile page has no Closed positions toggle")
        # The first toggle belongs to the profile positions panel.
        await toggle.first.click(timeout=self._timeout_ms())
        await page.wait_for_timeout(1500)

    async def _click_open_tab(self, page: Any) -> None:
        toggle = self._positions_toggle(page, "Open")
        count = await toggle.count()
        if count == 0:
            return
        await toggle.first.click(timeout=self._timeout_ms())
        await page.wait_for_timeout(1500)

    async def _collect_page_texts(self, page: Any) -> list[str]:
        return await page.evaluate(POSITION_ROWS_SCRIPT)

    async def _read_open_positions(self, page: Any, handle: str) -> list[dict[str, Any]]:
        # The profile renders the Open list by default; clicking the "Open"
        # half of the toggle actually switches to the viewer's own empty
        # panel, so the rows are read without touching the toggle.
        rows: list[dict[str, Any]] = []
        for text in await self._collect_page_texts(page):
            parsed = parse_position_row(text)
            if parsed:
                parsed["handle"] = handle
                rows.append(parsed)
        return rows

    async def _next_page_button(self, page: Any):
        """The Closed list paginates via nav[aria-label=Pagination]; advancing
        means clicking `Next page` until the site disables it."""
        return page.locator(
            "nav[aria-label='Pagination'] button[aria-label='Next page']"
        ).first

    async def _read_closed_positions(self, page: Any, handle: str) -> tuple[list[dict[str, Any]], int]:
        await self._click_closed_tab(page)
        rows: list[dict[str, Any]] = []
        page_number = 1
        while True:
            seen: set[str] = set()
            for text in await self._collect_page_texts(page):
                parsed = parse_closed_row(text)
                if parsed:
                    parsed["handle"] = handle
                    key = f"{parsed['symbol']}|{parsed['investedText']}|{parsed['pnlText']}"
                    if key not in seen:
                        seen.add(key)
                        rows.append(parsed)
            if page_number >= self.max_pages:
                LOGGER.warning("Closed-position pagination stopped at the %d-page cap", self.max_pages)
                break
            next_button = await self._next_page_button(page)
            if not await next_button.count():
                break
            try:
                await next_button.click(timeout=5000)
            except Exception:
                break  # `Next page` disabled on the last page
            await page.wait_for_timeout(1500)
            page_number += 1
            await self._throttle()
        return rows, page_number

    async def _read_swaps(self, page: Any, handle: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for text in await self._collect_page_texts(page):
            parsed = parse_swap_row(text)
            if parsed:
                parsed["handle"] = handle
                rows.append(parsed)
        return rows

    async def read_profile(self, handle: str, force: bool = False) -> ProfileReport:
        """Scrape one profile with all closed pages; cached for cache_seconds."""
        handle = str(handle or "").strip().lstrip("@")
        if not handle:
            raise FomoSiteProviderError("A profile handle is required")
        if not force and self.cache_seconds > 0:
            async with self._lock:
                now = time.monotonic()
                cached_at = self._cached_at.get(handle)
                if cached_at is not None and now - cached_at < self.cache_seconds:
                    return self._cache[handle]
        async with self._lock:
            report = await self._read_profile_uncached(handle)
            if self.cache_seconds > 0:
                self._cache[handle] = report
                self._cached_at[handle] = time.monotonic()
            return report

    async def _read_profile_uncached(self, handle: str) -> ProfileReport:
        self.read_count += 1
        context = await self._start_context()
        url = PROFILE_URL_TEMPLATE.format(handle=handle)
        page = await context.new_page()
        try:
            await self._throttle()
            await self._ensure_logged_in(page, url)
            await page.wait_for_timeout(2000)

            stats = parse_page_stats(await page.evaluate(BODY_TEXT_SCRIPT))
            stats["displayName"] = handle
            captured_at = datetime.now(UTC)

            open_rows = await self._read_open_positions(page, handle)
            closed_rows, pages_read = await self._read_closed_positions(page, handle)
            swap_rows = await self._read_swaps(page, handle)
            self.success_count += 1

            report = ProfileReport(handle=handle, captured_at=captured_at, stats=stats)
            for row in open_rows:
                item = build_open_position(row, captured_at)
                if item is not None:
                    balance, trade = item
                    balance.trader_platform_id = handle
                    trade.trader_platform_id = handle
                    report.open_positions.append(item)
            for row in closed_rows:
                trade = build_closed_position(row, captured_at)
                if trade is not None:
                    trade.trader_platform_id = handle
                    report.closed_trades.append(trade)
            for row in swap_rows:
                trade = build_swap(row, captured_at)
                if trade is not None:
                    trade.trader_platform_id = handle
                    report.swaps.append(trade)
            report.stats["closedScrapedPages"] = pages_read
            return report
        except FomoSiteProviderError:
            self.error_count += 1
            raise
        except Exception as exc:
            self.error_count += 1
            raise FomoSiteProviderError(
                f"Profile page for {handle} could not be read ({type(exc).__name__})"
            ) from exc
        finally:
            await page.close()

    def build_normalized_trader(self, report: ProfileReport) -> NormalizedTrader:
        return build_trader(report.handle, report.stats, report.captured_at)

    # BaseProvider surface ---------------------------------------------------

    async def get_trader(self, platform_trader_id: str) -> NormalizedTrader:
        report = await self.read_profile(platform_trader_id)
        return build_trader(platform_trader_id, report.stats, report.captured_at)

    async def get_trades(self, platform_trader_id: str) -> list[NormalizedTrade]:
        report = await self.read_profile(platform_trader_id)
        return [trade for _, trade in report.open_positions] + report.closed_trades

    async def get_balances(self, platform_trader_id: str) -> list[NormalizedBalance]:
        report = await self.read_profile(platform_trader_id)
        return [balance for balance, _ in report.open_positions]

    async def get_leaderboard(self) -> list[NormalizedTrader]:
        raise FomoSiteProviderError("fomo-site reads single profiles, not the leaderboard")
