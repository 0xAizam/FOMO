"""Deliver alert rules: new stored signals / early entries -> the users of a bot, once each.

* a rule only sees events created AFTER the rule (no flood of history);
* expired, muted and not-yet-registered users are skipped;
* an event is recorded in ``alert_deliveries`` only after it was really sent, so a failed send is retried next pass and
  a successful one is never repeated.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.consensus import LEVELS
from app.database.models import AlertDelivery, AlertRule, Bot, EarlyEntry, Signal
from app.services import bots as bot_service
from app.services import early_entries as ee
from app.services import signals as signal_service
from app.telegram.formatter import format_early_entry_alert, format_signal_alert

LOGGER = logging.getLogger(__name__)
MAX_EVENTS_PER_RULE = 20
Send = Callable[[int, int, str], Awaitable[bool]]  # (bot_id, chat_id, html) -> delivered?


async def _events(session: AsyncSession, rule: AlertRule) -> list[tuple[str, str]]:
    """[(dedupe_key, html)] for events matching the rule, oldest first."""
    params = rule.params or {}
    chains = set(params.get("chains") or [])
    since = rule.created_at
    out: list[tuple[str, str]] = []
    if rule.kind == "consensus_signal":
        floor = LEVELS.index(params.get("min_level", "moderate"))
        rows = (await session.scalars(select(Signal).where(Signal.detected_at >= since).order_by(Signal.detected_at))).all()
        for s in rows:
            if (chains and s.chain not in chains) or LEVELS.index(s.level) < floor:
                continue
            out.append((f"signal:{s.id}", format_signal_alert(signal_service.signal_dict(s))))
    elif rule.kind == "early_entry":
        floor = float(params.get("min_score", 60))
        rows = (await session.scalars(select(EarlyEntry).where(
            EarlyEntry.kind == "entry", EarlyEntry.score.is_not(None), EarlyEntry.created_at >= since
        ).order_by(EarlyEntry.created_at))).all()
        for e in rows:
            if (chains and e.chain not in chains) or float(e.score) < floor:
                continue
            out.append((f"early:{e.id}", format_early_entry_alert(ee.entry_dict(e))))
    return out[:MAX_EVENTS_PER_RULE]


async def dispatch(session: AsyncSession, send: Send, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    stats = {"sent": 0, "skipped": 0, "failed": 0}
    rules = (await session.scalars(select(AlertRule).join(Bot, Bot.id == AlertRule.bot_id)
                                   .where(AlertRule.enabled.is_(True), Bot.enabled.is_(True)))).all()
    for rule in rules:
        users = [u for u in await bot_service.list_users(session, rule.bot_id)
                 if u.chat_id is not None and not u.muted and bot_service.is_active(u, now)
                 and (rule.bot_user_id is None or u.id == rule.bot_user_id)]
        if not users:
            continue
        events = await _events(session, rule)
        for key, text in events:
            for user in users:
                done = await session.scalar(select(AlertDelivery.id).where(
                    AlertDelivery.rule_id == rule.id, AlertDelivery.bot_user_id == user.id, AlertDelivery.dedupe_key == key))
                if done:
                    stats["skipped"] += 1
                    continue
                try:
                    delivered = await send(rule.bot_id, int(user.chat_id), text)
                except Exception as exc:  # one bad chat must not stop the others
                    LOGGER.warning("alert rule %s delivery failed: %s", rule.id, type(exc).__name__)
                    delivered = False
                if not delivered:
                    stats["failed"] += 1
                    continue
                session.add(AlertDelivery(rule_id=rule.id, bot_user_id=user.id, dedupe_key=key, sent_at=now))
                await session.commit()
                stats["sent"] += 1
    return stats
