"""Watchlist signals: a big red candle followed by a big green one ("dump, then pump").

For every token on the watchlist the worker looks at the 5m / 15m / 1h / 4h candles. When a
candle falls by at least ``watch_signal_dump_pct`` (open -> close) and the NEXT candle rises by at
least ``watch_signal_pump_pct`` (open -> close), a ``GMGN_WATCH_SIGNAL`` alert is raised once per
pump candle and sent to Telegram with a chart.

GMGN requests are the scarce resource, so each pass checks only the (token, timeframe) pairs that
are due (5m often, 4h rarely) and stops after ``watch_signal_budget`` requests.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import watchlist_service
from app.services.alert_service import AlertService
from app.services.charts import RES_SECONDS, normalize_candles, render_chart_png

LOGGER = logging.getLogger(__name__)

HISTORY_CANDLES = 60  # one request returns enough candles for a chart as well as the check
CHECK_EVERY_SECONDS = {"5m": 60, "15m": 180, "1h": 600, "4h": 1800}


def find_dump_pump(
    candles: list[dict[str, float]], dump_pct: float = 10.0, pump_pct: float = 10.0,
    lookback: int = 3, now: float | None = None, resolution_seconds: int = 300,
) -> list[dict[str, Any]]:
    """Pairs of consecutive candles: a drop of >= dump_pct followed by a rise of >= pump_pct.

    Only the last ``lookback`` candle pairs are examined (older ones were already reported or
    are history). Moves are measured open -> close of each candle.
    """
    now = time.time() if now is None else now
    events = []
    start = max(1, len(candles) - lookback)
    for i in range(start, len(candles)):
        prev, cur = candles[i - 1], candles[i]
        if not prev["o"] or not cur["o"]:
            continue
        # rounded: a move of exactly 10% must count (0.9/1.0-1 is -0.09999999999999998 in floats)
        drop = round((prev["c"] / prev["o"] - 1) * 100, 6)
        rise = round((cur["c"] / cur["o"] - 1) * 100, 6)
        if drop <= -dump_pct and rise >= pump_pct:
            events.append({
                "t": cur["t"], "dump_t": prev["t"], "dump_pct": round(drop, 2), "pump_pct": round(rise, 2),
                "price": cur["c"], "forming": cur["t"] + resolution_seconds > now,
                "from_price": prev["o"],
            })
    return events


def signal_text(symbol: str, resolution: str, event: dict[str, Any]) -> str:
    state = "candle still forming" if event["forming"] else "candle closed"
    return (
        f"{symbol} {resolution}: red candle {event['dump_pct']:+.1f}% then a {event['pump_pct']:+.1f}% "
        f"pump ({state}) - dump-then-pump reversal pattern. Price {event['price']:.6g}"
    )


class SignalScanner:
    """Remembers when each (token, timeframe) was last checked and spends a request budget."""

    def __init__(self) -> None:
        self.last_checked: dict[tuple[str, str, str], float] = {}
        self.skipped_chains: set[str] = set()

    def due_pairs(self, items: list[Any], settings: Settings, now: float) -> list[tuple[float, Any, str]]:
        due = []
        for item in items:
            if item.chain not in settings.gmgn_chain_list:
                if item.chain not in self.skipped_chains:
                    self.skipped_chains.add(item.chain)
                    LOGGER.info("watch signals: %s is not on GMGN, no candles for %s", item.chain, item.symbol)
                continue
            for res in settings.watch_signal_timeframe_list:
                key = (item.chain, item.address, res)
                overdue = now - self.last_checked.get(key, 0) - CHECK_EVERY_SECONDS.get(res, 300)
                if overdue >= 0:
                    due.append((overdue, item, res))
        due.sort(key=lambda x: -x[0])
        return due

    async def scan(
        self, session: AsyncSession, settings: Settings, client: GmgnClient, alert_service: AlertService | None,
    ) -> dict[str, int]:
        if not settings.watch_signals_enabled:
            return {"checked": 0, "signals": 0, "errors": 0}
        items = await watchlist_service.list_items(session)
        now = time.time()
        checked = signals = errors = 0
        for _overdue, item, res in self.due_pairs(items, settings, now)[: settings.watch_signal_budget]:
            key = (item.chain, item.address, res)
            self.last_checked[key] = now
            seconds = RES_SECONDS[res]
            try:
                rows = await client.market_kline(
                    item.chain, item.address, res, since=int(now) - HISTORY_CANDLES * seconds, until=int(now),
                )
            except GmgnProviderError as exc:
                errors += 1
                LOGGER.warning("watch signals: %s %s failed: %s", item.symbol, res, exc)
                if "rate limit" in str(exc).lower() or "queue is full" in str(exc).lower():
                    break  # GMGN asked us to slow down: stop this pass
                continue
            checked += 1
            candles = normalize_candles(rows)
            events = find_dump_pump(
                candles, settings.watch_signal_dump_pct, settings.watch_signal_pump_pct,
                resolution_seconds=seconds, now=now,
            )
            for event in events:
                signals += await self._raise(session, item, res, event, candles, alert_service)
        return {"checked": checked, "signals": signals, "errors": errors}

    async def _raise(self, session, item, res: str, event: dict[str, Any], candles, alert_service) -> int:
        if alert_service is None:
            return 0
        symbol = item.symbol or item.address[:8]
        payload = {
            "type": "GMGN_WATCH_SIGNAL", "chain": item.chain, "address": item.address, "symbol": symbol,
            "text": signal_text(symbol, res, event), "resolution": res,
            "dump_pct": event["dump_pct"], "pump_pct": event["pump_pct"], "forming": event["forming"],
            "price": event["price"], "market": {"price_usd": event["price"]}, "source": "watchlist", "capturedAt": datetime.now(UTC).isoformat(),
        }
        created = await alert_service.create_provider_alert(
            session, payload, event_id=f"sig:{item.chain}:{item.address}:{res}:{event['t']}",
        )
        if not created:
            return 0
        send_photo = getattr(alert_service.notifier, "send_photo", None)
        if send_photo is not None:
            try:
                png = render_chart_png(candles, f"{symbol} · {item.chain}", res)
                await send_photo(png, f"{symbol} {res} chart")
            except Exception as exc:  # the text alert already went out; a chart is a bonus
                LOGGER.warning("watch signal chart not sent: %s", exc)
        return 1
