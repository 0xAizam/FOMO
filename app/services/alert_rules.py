"""Smart alert engine: rule kinds -> matching events -> the users of a bot, with cooldown, priority, history and retries.

* a rule only sees events created AFTER the rule (no flood of history);
* expired, muted and not-yet-registered users are skipped, and a bot with ``alerts_paused`` sends nothing;
* the bot's settings (networks, alert types, minimum score / liquidity / volume, maximum risk) filter every event; a
  value that is not known for an event never satisfies a threshold;
* every attempt is recorded in ``alert_deliveries`` (the message history): ``sent``, ``failed`` (retried with
  exponential backoff 1 min, 5 min, 30 min, 2 h, 12 h), ``dead`` (gave up after 6 attempts) or ``suppressed``
  (cooldown for the same token); a delivered event is never sent twice;
* high-priority events go first in a pass and are prefixed with 🚨.

Not implemented because the providers give no history to detect them from (they would need snapshots collected over
time first): new-token feed, liquidity increase/removal, volume spike, holder growth, risk increase, consensus change.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers.consensus import LEVELS
from app.database.models import (
    AlertDelivery,
    AlertRule,
    Bot,
    EarlyEntry,
    Signal,
    SmartMoneyTrade,
    TokenLifecycleEvent,
)
from app.services import bots as bot_service
from app.services import early_entries as ee
from app.services import intelligence as intel
from app.services import signals as signal_service
from app.services.smart_money import load_snapshot, stock_predicate
from app.telegram.formatter import (
    escape,
    format_early_entry_alert,
    format_signal_alert,
    money,
    short,
    token_links,
)

LOGGER = logging.getLogger(__name__)
MAX_EVENTS_PER_RULE = 20
MAX_SENDS_PER_PASS = 120
RETRY_MINUTES = (1, 5, 30, 120, 720)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
PRIORITY_ICON = {"high": "🚨 ", "normal": "", "low": ""}
Send = Callable[[int, int, str], Awaitable[bool]]  # (bot_id, chat_id, html) -> delivered?


@dataclass
class Event:
    key: str
    kind: str
    text: str
    chain: str | None = None
    token: str | None = None
    ctx: dict[str, Any] = field(default_factory=dict)  # score, liquidity_usd, volume_usd, risk_score (None = unknown)

    @property
    def subject(self) -> str | None:
        return f"{self.chain}:{self.token}" if self.token else None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ events

MEANING = {
    "BUY": "A wallet that GMGN tags as smart money / KOL bought this token.",
    "SELL": "A wallet that GMGN tags as smart money / KOL sold this token.",
    "MULTIPLE": "Several different smart wallets bought this token within the window.",
    "ACCUMULATION": "Smart wallets are buying much more than they sell: net money is flowing in.",
    "DISTRIBUTION": "Smart wallets are selling much more than they buy: net money is flowing out.",
    "CLUSTER": "Wallets that look linked (shared funder / transfers / repeated co-buying) bought together - treat them as one buyer, not as independent agreement.",
    "LIFECYCLE": "The token moved to another stage of its life, based on the stored data.",
    "RADAR PICK": "The radar's own recommendation: several kinds of stored evidence lined up. The targets and stop are statistical, learned from earlier picks - not a promise.",
    "PICK RESULT": "A pick the radar published has now reached its target, its stop or the end of its time window. This is the radar checking itself.",
    "LIQUIDITY": "The liquidity of this token fell sharply from its 24h peak: someone may be pulling the pool. Check before buying or holding.",
}


def _smart_text(title: str, chain: str, token: str, symbol: str | None, lines: list[str]) -> str:
    key = next((k for k in MEANING if k in title.upper()), None)
    meaning = [f"💡 <b>What this means:</b> {MEANING[key]}"] if key else []
    return "\n".join([f"{title} · <b>{escape(str(symbol or short(token)))}</b> <i>{escape(chain)}</i>", "━━━━━━━━━━━━━━━━━━", *lines, "", *meaning,
                     f"🔎 <b>Check first:</b> /check <code>{escape(token)}</code> · /trades", "", f"<code>{escape(token)}</code>", token_links(chain, token),
                     "<i>Information only, not financial advice.</i>"])[:4000]


async def _hot_context(session: AsyncSession, cache: dict, chain: str, token: str) -> dict[str, Any]:
    if "rows" not in cache:
        rows, _ = await load_snapshot(session, "hot_tokens")
        cache["rows"] = {(r.get("chain"), str(r.get("address", "")).lower()): r for r in rows or []}
    row = cache["rows"].get((chain, token.lower())) or {}
    return {"liquidity_usd": row.get("liquidity_usd"), "volume_usd": row.get("volume_usd"), "score": row.get("heat")}


async def events_for(session: AsyncSession, rule: AlertRule, now: datetime) -> list[Event]:
    """The rule's events with their texts. The texts carry each token's X / website / Telegram links, which are read from a cache:
    when the first pass finds tokens whose links are not cached yet, they are fetched and the texts are built once more."""
    from app.services import token_socials

    events = await _build_events(session, rule, now)
    pairs = [(e.chain, e.token) for e in events if e.chain and e.token]
    if pairs and any(not token_socials.cached(c, t) for c, t in pairs):
        before = {(c, t): token_socials.cached(c, t) for c, t in pairs}
        await token_socials.prefetch(pairs)
        if any(token_socials.cached(c, t) != before[(c, t)] for c, t in pairs):
            events = await _build_events(session, rule, now)
    return events


async def _build_events(session: AsyncSession, rule: AlertRule, now: datetime) -> list[Event]:
    params = rule.params or {}
    since, kind = _aware(rule.created_at), rule.kind
    cache: dict = {}
    out: list[Event] = []
    if kind == "consensus_signal":
        floor = LEVELS.index(params.get("min_level", "moderate"))
        for s in (await session.scalars(select(Signal).where(Signal.detected_at >= since).order_by(Signal.detected_at))).all():
            if LEVELS.index(s.level) >= floor:
                out.append(Event(f"signal:{s.id}", kind, format_signal_alert(signal_service.signal_dict(s)), s.chain, s.token_address,
                                 {"score": float(s.score), "liquidity_usd": float(s.liquidity_usd) if s.liquidity_usd is not None else None,
                                  "risk_score": float(s.risk_score) if s.risk_score is not None else None}))
    elif kind == "early_entry":
        floor = float(params.get("min_score", 60))
        for e in (await session.scalars(select(EarlyEntry).where(
                EarlyEntry.kind == "entry", EarlyEntry.score.is_not(None), EarlyEntry.created_at >= since).order_by(EarlyEntry.created_at))).all():
            if float(e.score) >= floor:
                out.append(Event(f"early:{e.id}", kind, format_early_entry_alert(ee.entry_dict(e)), e.chain, e.token_address,
                                 {"score": float(e.score), **{k: v for k, v in (await _hot_context(session, cache, e.chain, e.token_address)).items() if k != "score"}}))
    elif kind in ("smart_money_buy", "smart_money_sell"):
        side, minimum = ("buy" if kind.endswith("buy") else "sell"), float(params.get("min_usd", 1000))
        for t in (await session.scalars(select(SmartMoneyTrade).where(
                SmartMoneyTrade.traded_at >= since, SmartMoneyTrade.side == side, SmartMoneyTrade.amount_usd >= minimum)
                .order_by(SmartMoneyTrade.traded_at))).all():
            title = "🧠 <b>SMART MONEY BUY</b>" if side == "buy" else "📤 <b>SMART MONEY SELL</b>"
            line = f"{escape(str(t.wallet_name or short(t.wallet)))} {side} {money(float(t.amount_usd))}"
            out.append(Event(f"smt:{t.id}", kind, _smart_text(title, t.chain, t.token_address, t.token_symbol, [line]), t.chain, t.token_address,
                             await _hot_context(session, cache, t.chain, t.token_address)))
    elif kind in ("multi_smart_buys", "whale_accumulation", "whale_distribution", "wallet_cluster_activity"):
        window = int(params.get("window_minutes", 60))
        start = max(since, now - timedelta(minutes=window))
        rows = (await session.scalars(select(SmartMoneyTrade).where(SmartMoneyTrade.traded_at >= start, SmartMoneyTrade.traded_at <= now))).all()
        per: dict[tuple[str, str], list[SmartMoneyTrade]] = defaultdict(list)
        for t in rows:
            per[(t.chain, t.token_address)].append(t)
        bucket = int(now.timestamp() // (window * 60))
        clusters: dict[str, dict[str, str]] = {}
        for (chain, token), trades in per.items():
            buys = [t for t in trades if t.side == "buy"]
            net = sum(float(t.amount_usd or 0) * (1 if t.side == "buy" else -1) for t in trades)
            symbol = next((t.token_symbol for t in trades if t.token_symbol), None)
            ctx = await _hot_context(session, cache, chain, token)
            if kind == "multi_smart_buys":
                wallets = {t.wallet for t in buys}
                if len(wallets) >= int(params.get("min_wallets", 3)):
                    out.append(Event(f"multi:{chain}:{token}:{bucket}", kind, _smart_text("👥 <b>MULTIPLE SMART BUYS</b>", chain, token, symbol,
                                     [f"{len(wallets)} smart wallets bought {money(sum(float(t.amount_usd or 0) for t in buys))} in {window} min"]),
                                     chain, token, ctx))
            elif kind == "whale_accumulation":
                if net >= float(params.get("min_net_usd", 20_000)) and len({t.wallet for t in buys}) >= 2:
                    out.append(Event(f"acc:{chain}:{token}:{bucket}", kind, _smart_text("🐋 <b>WHALE ACCUMULATION</b>", chain, token, symbol,
                                     [f"net inflow {money(net)} in {window} min"]), chain, token, ctx))
            elif kind == "whale_distribution":
                if -net >= float(params.get("min_net_usd", 20_000)):
                    out.append(Event(f"dist:{chain}:{token}:{bucket}", kind, _smart_text("🐋 <b>WHALE DISTRIBUTION</b>", chain, token, symbol,
                                     [f"net outflow {money(-net)} in {window} min"]), chain, token, ctx))
            else:
                if chain not in clusters:
                    clusters[chain] = await intel.cluster_map(session, chain)
                by_cluster: dict[str, set[str]] = defaultdict(set)
                for t in buys:
                    if clusters[chain].get(t.wallet):
                        by_cluster[clusters[chain][t.wallet]].add(t.wallet)
                for key, members in by_cluster.items():
                    if len(members) >= 2:
                        out.append(Event(f"cluster:{key}:{token}:{bucket}", kind, _smart_text("🕸 <b>WALLET CLUSTER ACTIVITY</b>", chain, token, symbol,
                                         [f"{len(members)} linked wallets (cluster {key[:6]}) bought within {window} min - not independent buyers"]),
                                         chain, token, ctx))
    elif kind == "new_pick":
        from app.database.models import Pick

        for p in (await session.scalars(select(Pick).where(Pick.created_at >= since).order_by(Pick.created_at))).all():
            if float(p.score) < float(params.get("min_score", 0)):
                continue
            from app.services import picks as picks_service
            from app.telegram.formatter import format_pick_message

            d = picks_service.pick_dict(p, full=True)
            out.append(Event(f"pick:{p.id}", kind, format_pick_message(d, d["features"]), p.chain, p.token_address,
                             await _hot_context(session, cache, p.chain, p.token_address)))
    elif kind == "pick_result":
        from app.database.models import Pick

        label = {"target1": "✅ target 1 reached", "target2": "✅ target 2 reached", "stopped": "❌ stop hit", "expired": "⏱ time window ended"}
        for p in (await session.scalars(select(Pick).where(Pick.closed_at >= since, Pick.status == "closed").order_by(Pick.closed_at))).all():
            if p.result not in label:
                continue
            from app.services import picks as picks_service
            from app.telegram.formatter import format_pick_result

            out.append(Event(f"pickres:{p.id}", kind, format_pick_result(picks_service.pick_dict(p)), p.chain, p.token_address,
                             await _hot_context(session, cache, p.chain, p.token_address)))
    elif kind == "liquidity_removal":
        from app.services import token_history

        for d in await token_history.liquidity_drops(session, since, now):
            bucket = int(now.timestamp() // 21_600)                      # at most one alert per token per 6 hours
            out.append(Event(f"liq:{d['chain']}:{d['token']}:{bucket}", kind, _smart_text("💧 <b>LIQUIDITY DROP</b>", d["chain"], d["token"], None,
                                                                                              [escape(d["evidence"])]),
                             d["chain"], d["token"], await _hot_context(session, cache, d["chain"], d["token"])))
    elif kind == "lifecycle_change":
        stages = set(params.get("stages") or [])
        for e in (await session.scalars(select(TokenLifecycleEvent).where(TokenLifecycleEvent.at >= since).order_by(TokenLifecycleEvent.at))).all():
            if e.previous_stage is None or (stages and e.stage not in stages):
                continue                                   # the first recorded stage is not a change
            text = _smart_text("🔄 <b>LIFECYCLE CHANGE</b>", e.chain, e.token_address, e.token_symbol,
                               [f"{escape(e.previous_stage)} → <b>{escape(e.stage)}</b> ({escape(e.confidence)} confidence)"])
            out.append(Event(f"life:{e.id}", kind, text, e.chain, e.token_address, await _hot_context(session, cache, e.chain, e.token_address)))
    return out[:MAX_EVENTS_PER_RULE]


# ------------------------------------------------------------------ settings

def passes_settings(settings: dict[str, Any], rule_kind: str, event: Event, params: dict[str, Any]) -> bool:
    networks = set(params.get("chains") or []) | set()
    if networks and event.chain not in networks:
        return False
    if settings.get("networks") and event.chain not in settings["networks"]:
        return False
    if settings.get("alert_types") and rule_kind not in settings["alert_types"]:
        return False
    for key, ctx_key in (("min_score", "score"), ("min_liquidity_usd", "liquidity_usd"), ("min_volume_usd", "volume_usd")):
        if key in settings:
            value = event.ctx.get(ctx_key)
            if value is None or float(value) < settings[key]:
                return False                                # unknown never passes a threshold
    if "max_risk_score" in settings:
        risk = event.ctx.get("risk_score")
        if risk is None or float(risk) > settings["max_risk_score"]:
            return False
    return True


# ------------------------------------------------------------------ per-user preferences

def in_quiet_hours(prefs: dict[str, Any] | None, now: datetime) -> bool:
    prefs = prefs or {}
    start, end = prefs.get("quiet_start"), prefs.get("quiet_end")
    if start is None or end is None:
        return False
    hour = (now.astimezone(UTC) + timedelta(hours=float(prefs.get("utc_offset") or 0))).hour
    return start <= hour < end if start < end else hour >= start or hour < end         # a window may cross midnight


def prefs_block(prefs: dict[str, Any] | None, priority: str, now: datetime, sent_last_hour: int) -> str | None:
    """Why this user should not get this alert right now ('quiet' / 'cap'), or None. High priority may break quiet hours (default) but never the cap."""
    prefs = prefs or {}
    if in_quiet_hours(prefs, now) and not (priority == "high" and prefs.get("quiet_allows_high", True)):
        return "quiet"
    if prefs.get("max_per_hour") and sent_last_hour >= int(prefs["max_per_hour"]):
        return "cap"
    return None


# ------------------------------------------------------------------ dispatch

def _error(exc: Exception | None) -> str:
    return (f"{type(exc).__name__} while sending" if exc else "Telegram refused or could not deliver the message")[:300]


async def _attempt(send: Send, bot_id: int, chat_id: int, text: str, token: tuple[str, str] | None = None) -> tuple[bool, str | None]:
    try:
        delivered = await send(bot_id, chat_id, text, token) if token and getattr(send, "accepts_token", False) else await send(bot_id, chat_id, text)
        return (True, None) if delivered else (False, _error(None))
    except Exception as exc:  # one bad chat must not stop the others
        LOGGER.warning("alert delivery failed: %s", type(exc).__name__)
        return False, _error(exc)


def _record_failure(row: AlertDelivery, error: str | None, now: datetime) -> None:
    row.last_error = error
    if row.attempts >= MAX_ATTEMPTS:
        row.status, row.next_retry_at = "dead", None
    else:
        row.status = "failed"
        row.next_retry_at = now + timedelta(minutes=RETRY_MINUTES[row.attempts - 1])


def event_token(event: Event) -> tuple[str, str] | None:
    return (event.chain, event.token) if event.chain and event.token else None


async def _drop_stocks(session: AsyncSession, events: list[Event]) -> list[Event]:
    """Tokenized stocks (and EXCLUDE_SYMBOLS) never produce an alert, whatever the rule kind."""
    tokens = {e.token for e in events if e.token}
    if not tokens:
        return events
    hidden = await stock_predicate(session)
    symbols = {(c, t.lower()): s for c, t, s in (await session.execute(
        select(SmartMoneyTrade.chain, SmartMoneyTrade.token_address, SmartMoneyTrade.token_symbol)
        .where(SmartMoneyTrade.token_address.in_(tokens), SmartMoneyTrade.token_symbol.is_not(None)).distinct())).all()}
    return [e for e in events if not (e.token and hidden(e.chain, symbols.get((e.chain, e.token.lower())), e.token))]


async def dispatch(session: AsyncSession, send: Send, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    stats = {"sent": 0, "skipped": 0, "failed": 0, "suppressed": 0, "retried": 0, "dead": 0}
    budget = MAX_SENDS_PER_PASS
    rules = (await session.scalars(select(AlertRule).join(Bot, Bot.id == AlertRule.bot_id)
                                   .where(AlertRule.enabled.is_(True), Bot.enabled.is_(True)))).all()
    rules.sort(key=lambda r: PRIORITY_RANK.get(r.priority, 1))
    bots = {b.id: b for b in (await session.scalars(select(Bot))).all()}
    for rule in rules:
        settings = (bots[rule.bot_id].settings or {})
        if settings.get("alerts_paused"):
            continue
        users = [u for u in await bot_service.list_users(session, rule.bot_id)
                 if u.chat_id is not None and not u.muted and bot_service.is_active(u, now)
                 and (rule.bot_user_id is None or u.id == rule.bot_user_id)]
        if not users:
            continue
        params = rule.params or {}
        icon = PRIORITY_ICON.get(rule.priority, "")
        events = [e for e in await events_for(session, rule, now) if passes_settings(settings, rule.kind, e, params)]
        events = await _drop_stocks(session, events)
        for event in events:
            for user in users:
                row = await session.scalar(select(AlertDelivery).where(
                    AlertDelivery.rule_id == rule.id, AlertDelivery.bot_user_id == user.id, AlertDelivery.dedupe_key == event.key))
                if row is not None:
                    if row.status == "failed" and row.next_retry_at and _aware(row.next_retry_at) <= now and budget > 0:
                        budget -= 1
                        ok, error = await _attempt(send, rule.bot_id, int(user.chat_id), row.text or event.text, event_token(event))
                        row.attempts += 1
                        if ok:
                            row.status, row.next_retry_at, row.last_error = "sent", None, None
                            stats["sent"] += 1
                            stats["retried"] += 1
                        else:
                            _record_failure(row, error, now)
                            stats["dead" if row.status == "dead" else "failed"] += 1
                        await session.commit()
                    else:
                        stats["skipped"] += 1
                    continue
                if rule.cooldown_minutes and event.subject:
                    recent = await session.scalar(select(AlertDelivery.id).where(
                        AlertDelivery.rule_id == rule.id, AlertDelivery.bot_user_id == user.id, AlertDelivery.subject == event.subject,
                        AlertDelivery.status == "sent", AlertDelivery.sent_at >= now - timedelta(minutes=rule.cooldown_minutes)))
                    if recent:
                        session.add(AlertDelivery(rule_id=rule.id, bot_user_id=user.id, dedupe_key=event.key, sent_at=now, status="suppressed",
                                                  attempts=0, subject=event.subject, kind=event.kind, priority=rule.priority))
                        await session.commit()
                        stats["suppressed"] += 1
                        continue
                if user.prefs:
                    sent_hour = await session.scalar(select(func.count(AlertDelivery.id)).where(
                        AlertDelivery.bot_user_id == user.id, AlertDelivery.status == "sent", AlertDelivery.sent_at >= now - timedelta(hours=1))) or 0
                    reason = prefs_block(user.prefs, rule.priority, now, int(sent_hour))
                    if reason:
                        session.add(AlertDelivery(rule_id=rule.id, bot_user_id=user.id, dedupe_key=event.key, sent_at=now, status="suppressed", attempts=0,
                                                  subject=event.subject, kind=event.kind, priority=rule.priority, last_error=f"your preference: {reason}"))
                        await session.commit()
                        stats["suppressed"] += 1
                        continue
                if budget <= 0:
                    continue                                  # picked up on the next pass
                budget -= 1
                text = icon + event.text
                ok, error = await _attempt(send, rule.bot_id, int(user.chat_id), text, event_token(event))
                row = AlertDelivery(rule_id=rule.id, bot_user_id=user.id, dedupe_key=event.key, sent_at=now, attempts=1,
                                    subject=event.subject, kind=event.kind, priority=rule.priority, text=text[:4000],
                                    status="sent" if ok else "failed")
                if not ok:
                    _record_failure(row, error, now)
                session.add(row)
                await session.commit()
                stats["sent" if ok else "failed"] += 1
    return stats
