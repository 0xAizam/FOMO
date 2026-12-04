import asyncio
import inspect
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Alert
from app.monitoring.deduplication import Deduplicator
from app.telegram.formatter import MARKET_KEYS, format_alert, format_token_alert
from app.telegram.formatter_fa import format_token_alert_fa


class AlertService:
    def __init__(self, deduplicator: Deduplicator | None = None, notifier=None) -> None:
        self.deduplicator = deduplicator or Deduplicator()
        self.notifier = notifier

    async def claim_event(self, event_key: str) -> bool:
        return await self.deduplicator.claim(event_key)

    async def create_alert(
        self, session: AsyncSession, trader_id: int | None, alert_type: str,
        payload: dict, event_id: str,
    ) -> Alert | None:
        key = f"{alert_type}:{trader_id}:{event_id}"
        if not await self.claim_event(key):
            return None
        existing = await session.scalar(select(Alert).where(Alert.event_key == key))
        if existing:
            return None
        alert = Alert(trader_id=trader_id, alert_type=alert_type, event_key=key, payload=dict(payload))   # a copy: filling the market later is a real change
        session.add(alert)
        await session.flush()
        await session.commit()  # release the write lock before any network call (Telegram)
        if self.notifier:
            if payload.get("text") and (alert_type.startswith("GMGN_") or payload.get("address")):
                extra = {}
                if getattr(self.notifier, "supports_buttons", False) and payload.get("address") and payload.get("chain"):
                    extra["token"] = (payload["chain"], payload["address"])      # Check / Holders / Trades / chart buttons
                await self._fill_market(session, payload)
                from app.services import (
                    token_socials,  # X / website / Telegram links for the message
                )

                await token_socials.prefetch([(payload.get("chain"), payload.get("address"))])
                alert.payload = dict(payload)   # keep the market figures that were sent
                if "fa" in inspect.signature(self.notifier.send).parameters:              # Persian copy for chats set to /lang fa
                    extra["fa"] = format_token_alert_fa(alert_type, payload)
                if await self.notifier.send(format_token_alert(alert_type, payload), html=True, **extra):
                    alert.sent_at = datetime.now(UTC)
                return alert
            else:
                username = payload.get("username") or payload.get("trader", {}).get("username", "unknown")
                message = format_alert(
                    alert_type, username, payload.get("whale_score"),
                    payload.get("confidence", payload.get("score_confidence")),
                    payload.get("classification"), payload.get("rank"),
                )
            if await self.notifier.send(message):
                alert.sent_at = datetime.now(UTC)
        return alert

    @staticmethod
    async def _fill_market(session: AsyncSession, payload: dict) -> None:
        """Market cap, liquidity, volume and price changes from the latest hot-token snapshot when the alert itself lacks them."""
        if not payload.get("address"):
            return
        try:
            # local import: smart_money imports this module
            from app.services.smart_money import load_snapshot

            rows, _ = await load_snapshot(session, "hot_tokens")
        except Exception:
            rows = []
        addr = str(payload["address"]).lower()
        row = next((r for r in rows or [] if str(r.get("address", "")).lower() == addr and r.get("chain") == payload.get("chain")), None)
        market = dict(payload.get("market") or {})
        if row:
            for key in MARKET_KEYS:
                if market.get(key) is None and row.get(key) is not None:
                    market[key] = row[key]
        if market.get("market_cap_usd") is None and payload.get("chain"):
            live = await AlertService._live_market(payload["chain"], payload["address"])
            for key in MARKET_KEYS:   # the live figures are newer than anything stored with the alert
                if live.get(key) is not None:
                    market[key] = live[key]
        payload["market"] = market

    @staticmethod
    async def _live_market(chain: str, address: str) -> dict:
        """The token's market right now from DexScreener / GeckoTerminal (free, no GMGN quota); {} on any failure."""
        from app.providers.public_markets import PublicMarkets

        public = PublicMarkets(timeout_seconds=8)
        try:
            return await asyncio.wait_for(public.market_snapshot(chain, address), 12) or {}
        except Exception:
            return {}
        finally:
            await public.aclose()

    async def evaluate_score(self, session: AsyncSession, trader_id: int, score, previous, username: str | None, rank: int | None, threshold: float = 75, confidence_threshold: float = 70) -> Alert | None:
        if score.score is None or score.confidence < confidence_threshold:
            return None
        if score.score < threshold or (previous and previous.whale_score is not None and float(previous.whale_score) >= threshold):
            return None
        return await self.create_alert(
            session, trader_id, "NEW_SMART_WHALE",
            {"username": username, "whale_score": score.score, "confidence": score.confidence, "classification": score.classification, "rank": rank, "source": "FOMOAPI"},
            str(datetime.now(UTC).timestamp()),
        )

    async def create_provider_alert(self, session: AsyncSession, payload: dict, event_id: str | None = None) -> Alert | None:
        event_key = event_id or payload.get("eventId") or payload.get("id") or str(payload)
        alert_type = f"{payload.get('type', 'ALERT')}".upper() if payload.get("type", "").startswith("GMGN_") else f"FOMO_{str(payload.get('type', 'ALERT')).upper()}"
        return await self.create_alert(session, None, alert_type, payload, event_key)
