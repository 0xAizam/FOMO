"""Persist fomo.family logged-in profile reads and turn them into reports.

The service bridges `FomoSiteProvider` to the same repository layer the rest of
the app uses, so a scraped profile lands in the familiar traders / trades /
balance_snapshots tables and shows up in existing API endpoints as platform
`fomo-site`. When `FOMO_API_KEY` is configured, each read is also enriched from
api.fomoapi.io: the open-position total PnL is split into realized + unrealized
and full buy/sell counts are recovered (the website's swap feed only lists
recent trades).
"""

import logging
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.database.repository import TraderRepository
from app.providers.fomo_site import FomoSiteProvider, FomoSiteProviderError, ProfileReport

LOGGER = logging.getLogger(__name__)


class FomoSiteDisabledError(RuntimeError):
    """The feature is switched off in settings."""


class FomoSiteService:
    """One provider instance shared by API and worker; per-handle persistence."""

    def __init__(self, settings: Settings, provider: FomoSiteProvider | None = None) -> None:
        self.settings = settings
        self.provider = provider or FomoSiteProvider(
            base_url=settings.fomo_site_base_url,
            google_email=settings.fomo_site_google_email,
            google_password=settings.fomo_site_google_password,
            storage_dir=settings.fomo_site_storage_dir,
            headless=settings.fomo_site_headless,
            executable_path=settings.browser_executable_path,
            render_timeout_seconds=settings.fomo_site_render_timeout_seconds,
            request_delay_seconds=settings.fomo_site_request_delay_seconds,
            cache_seconds=settings.fomo_site_cache_seconds,
            max_pages=settings.fomo_site_max_pages,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.settings.fomo_site_enabled)

    async def apply_credentials(self, google_email: str, google_password: str) -> None:
        """Override the .env Google credentials for the next login (Track User
        dialog). The provider keeps the existing browser session untouched, so
        this only matters when a fresh login is actually needed."""
        provider = self.provider
        provider.google_email = google_email
        provider.google_password = google_password

    async def _api_enrich(self, report: ProfileReport) -> None:
        """Split open-position total PnL and recover full buy/sell counts using
        api.fomoapi.io. Silently skips when no key is set or the handle is
        unknown there — the website figures remain the fallback."""
        api_key = self.settings.fomo_api_key
        if not api_key:
            return
        url = f"{self.settings.fomo_api_base_url}/v2/users/{report.handle}/trades"
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                response = await client.get(
                    url, params={"limit": 100},
                    headers={"Authorization": f"Bearer {api_key}", "accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
        except Exception as exc:
            LOGGER.info("fomo-site API enrichment unavailable for %s: %s", report.handle, type(exc).__name__)
            return
        trades = payload.get("trades") or []
        if not trades:
            return
        splits: dict[str, tuple[Decimal, Decimal]] = {}
        # api.fomoapi.io returns positions (no per-swap side), but each position
        # carries avgEntry/avgExit prices and its notional `amount`. Buys $ and
        # sells $ per token are therefore derived from position flows:
        #   bought $ = amount × avgEntryPrice, sold $ = amount × avgExitPrice.
        splits: dict[str, tuple[Decimal, Decimal]] = {}
        flows: dict[str, dict[str, Decimal]] = {}
        counts: dict[str, dict[str, int]] = {}
        for trade in trades:
            symbol = ((trade.get("token") or {}).get("symbol") or "").upper()
            if not symbol:
                continue
            flow = flows.setdefault(symbol, {"bought": Decimal(0), "sold": Decimal(0), "positions": 0})
            amount = Decimal(str(trade.get("amount") or 0))
            entry = Decimal(str(trade.get("avgEntryPrice") or 0))
            exit_price = Decimal(str(trade.get("avgExitPrice") or 0))
            flow["bought"] += amount * entry
            if trade.get("status") == "closed":
                flow["sold"] += amount * exit_price
            flow["positions"] += 1
            counts.setdefault(symbol, {"buys": 0, "sells": 0})
            if trade.get("status") == "open":
                realized = Decimal(str(trade.get("realizedPnlUsd") or 0))
                unrealized = Decimal(str(trade.get("unrealizedPnlUsd") or 0))
                prev = splits.get(symbol, (Decimal(0), Decimal(0)))
                splits[symbol] = (prev[0] + realized, prev[1] + unrealized)
        if splits:
            report.apply_pnl_split(splits)
        report.stats["apiSwapCounts"] = counts
        report.stats["apiFlows"] = {
            symbol: {"boughtUsd": flow["bought"], "soldUsd": flow["sold"], "positions": flow["positions"]}
            for symbol, flow in flows.items()
        }
        report.stats["apiEnriched"] = True
        LOGGER.info(
            "fomo-site enriched %s from api.fomoapi.io: %d split tokens, %d count entries",
            report.handle, len(splits), len(counts),
        )

    def watch_handles(self) -> list[str]:
        return [
            handle.strip().lstrip("@")
            for handle in self.settings.fomo_site_watch_handles.split(",")
            if handle.strip()
        ]

    async def sync_profile(self, session: AsyncSession, handle: str) -> dict[str, Any]:
        """Read one profile, persist everything, and return the summary report."""
        if not self.enabled:
            raise FomoSiteDisabledError(
                "Set FOMO_SITE_ENABLED=true (and the Google credentials) to use this feature"
            )
        report = await self.provider.read_profile(handle)
        await self._api_enrich(report)
        return await self.persist_report(session, report)

    async def persist_report(self, session: AsyncSession, report: ProfileReport) -> dict[str, Any]:
        repository = TraderRepository(session)
        trader = await repository.upsert_snapshot(
            self.provider.build_normalized_trader(report)
        )
        new_trades = 0
        new_balances = 0
        seen_keys: set[str] = set()
        # The shared persist_trade dedupe also matches rows whose
        # platform_trade_id is NULL, so two site rows in one batch would shadow
        # each other. Assign distinct pseudo trade ids and persist one by one.
        batch: list = []
        for _, trade in report.open_positions:
            batch.append(("open", trade))
        for trade in report.closed_trades:
            batch.append(("closed", trade))
        for trade in report.swaps:
            batch.append(("swap", trade))
        for index, (_, trade) in enumerate(batch):
            trade.platform_trade_id = f"{report.handle}:{report.captured_at.isoformat()}:{index}"
            key = trade.platform_trade_id
            if key in seen_keys:
                continue
            seen_keys.add(key)
            if await repository.persist_trade(trader.id, trade) is not None:
                new_trades += 1
        for balance, _ in report.open_positions:
            if await repository.persist_balance(trader.id, balance) is not None:
                new_balances += 1
        await session.commit()
        summary = report.summary()
        summary.update({
            "traderId": trader.id,
            "newTrades": new_trades,
            "newBalances": new_balances,
        })
        LOGGER.info(
            "fomo-site profile %s synced: %d open, %d closed, %d swaps (%d new trades)",
            report.handle, len(report.open_positions), len(report.closed_trades),
            len(report.swaps), new_trades,
        )
        return summary

    async def refresh_watchlist(self, session: AsyncSession) -> list[dict[str, Any]]:
        """Periodic worker entry: refresh every handle in FOMO_SITE_WATCH_HANDLES."""
        results: list[dict[str, Any]] = []
        for handle in self.watch_handles():
            try:
                results.append(await self.sync_profile(session, handle))
            except FomoSiteProviderError as exc:
                LOGGER.warning("fomo-site refresh failed for %s: %s", handle, exc)
                results.append({"handle": handle, "error": str(exc)})
        return results

    async def aclose(self) -> None:
        await self.provider.aclose()
