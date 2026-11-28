"""AI intelligence layer: explanations and answers grounded ONLY in FOMO's own stored / live data.

How it stays honest
* the model never sees the internet or a free-form prompt about the market: every request carries a JSON of FACTS read from
  the database (and, if asked, from GMGN) and the system prompt forbids anything outside them;
* when the facts are missing, the answer must say that the data is insufficient;
* after the model answers, every number in the text is checked against the facts. Numbers that do not appear in the facts
  are listed in ``unsupported_numbers`` and ``grounded`` is false - the UI shows a warning instead of trusting the text;
* the layer is OFF unless ``ANTHROPIC_API_KEY`` is configured; nothing is simulated and no canned answers are returned.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.database.models import AuditLog, Signal, TokenLifecycleEvent
from app.services import discovery_filters as df
from app.services import intelligence as intel
from app.services import provider_health, token_intel
from app.services import signals as signal_service
from app.services import smart_money as sm
from app.services import wallet_intel as wi

LOGGER = logging.getLogger(__name__)
API_URL = "https://api.anthropic.com/v1/messages"

SYSTEM_PROMPT = (
    "You are the analyst inside FOMO, a smart-money and token-intelligence platform. You receive FACTS as JSON. "
    "Rules you must never break: (1) use ONLY the facts - never use outside knowledge about prices, tokens, wallets, news or "
    "events; (2) never invent, estimate or round numbers - quote values exactly as given; (3) if the facts do not contain what is "
    "needed, say plainly that the data is insufficient and name what is missing (see the 'missing' / 'limitations' fields); "
    "(4) a value of null means unknown - never treat unknown as good or safe; (5) never promise profit, never give financial "
    "advice, and say that risk checks only find red flags and cannot prove safety; (6) be concise and structured. "
    "Answer in the language requested."
)


class AiNotConfigured(RuntimeError):
    pass


class AiError(RuntimeError):
    pass


class LLMClient(Protocol):
    async def complete(self, system: str, user: str) -> str: ...


class AnthropicClient:
    def __init__(self, api_key: str, model: str, timeout: float = 60.0, client: httpx.AsyncClient | None = None) -> None:
        self._key, self.model = api_key, model
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def complete(self, system: str, user: str) -> str:
        try:
            response = await self._client.post(API_URL, headers={"x-api-key": self._key, "anthropic-version": "2023-06-01",
                                                                 "content-type": "application/json"},
                                               json={"model": self.model, "max_tokens": 1200, "temperature": 0, "system": system,
                                                     "messages": [{"role": "user", "content": user}]})
        except httpx.HTTPError as exc:
            raise AiError(f"the AI provider could not be reached ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise AiError(f"the AI provider answered HTTP {response.status_code}")   # the body is not echoed
        try:
            blocks = response.json().get("content") or []
            return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        except (ValueError, AttributeError) as exc:
            raise AiError("the AI provider returned an unreadable answer") from exc

    async def aclose(self) -> None:
        await self._client.aclose()


def get_client(settings: Settings) -> LLMClient:
    if not settings.anthropic_api_key:
        raise AiNotConfigured("The AI layer is off: set ANTHROPIC_API_KEY in .env to enable it. Nothing is answered without real model access.")
    return AnthropicClient(settings.anthropic_api_key, settings.ai_model)


# ------------------------------------------------------------------ facts

def _clip(facts: dict[str, Any], limit: int) -> dict[str, Any]:
    """Keep the facts under ``limit`` characters by trimming the longest lists first; says so in ``truncated``."""
    def size() -> int:
        return len(json.dumps(facts, default=str))

    trimmed = []
    while size() > limit:
        longest = max(((k, v) for k, v in _walk(facts) if isinstance(v, list) and len(v) > 3), key=lambda kv: len(json.dumps(kv[1], default=str)), default=None)
        if longest is None:
            break
        longest[1][:] = longest[1][: max(3, len(longest[1]) // 2)]
        trimmed.append(longest[0])
    if trimmed:
        facts["truncated"] = sorted(set(trimmed))
    return facts


def _walk(node: Any, path: str = ""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _walk(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        yield path, node
        for item in node:
            yield from _walk(item, path)


async def token_facts(session: AsyncSession, chain: str | None, address: str, report: dict[str, Any] | None = None) -> dict[str, Any]:
    profile = await token_intel.token_profile(session, chain, address, report)
    keep = ("chain", "token_address", "as_of", "live", "info", "risk", "holders", "smart_money", "lifecycle", "signals", "early_entries",
            "price_history", "data_quality", "missing", "watchlisted")
    facts = {k: profile.get(k) for k in keep}
    if facts.get("price_history"):
        points = facts["price_history"]["points"]
        facts["price_history"] = {**facts["price_history"], "points": points[:: max(1, len(points) // 20)][-20:]}
    if facts.get("holders"):
        facts["holders"] = {**facts["holders"], "top": (facts["holders"].get("top") or [])[:5]}
    return json.loads(json.dumps(facts, default=str))


async def wallet_facts(session: AsyncSession, chain: str | None, address: str) -> dict[str, Any]:
    from app.analyzers import wallet_behavior as wb
    from app.database.models import WalletTrade
    from app.services import early_entries as ee

    chain = await wi.resolve_wallet_chain(session, address, chain)
    wallet = await wi.get_wallet(session, chain, address)
    report = await wi.compute_performance(session, wallet, persist=False)
    now = datetime.now(UTC)
    raw = [wi.trade_row_dict(t) for t in (await session.scalars(select(WalletTrade).where(
        WalletTrade.chain == chain, WalletTrade.wallet == address).order_by(WalletTrade.traded_at))).all()]
    windows = {w: {k: v for k, v in report["windows"][w].items() if not k.startswith("_") and k != "warnings"} for w in ("30d", "all")}
    facts = {"chain": chain, "wallet": address, "name": wallet.name, "tracked": bool(wallet.tracked),
             "provider": await wi.provider_snapshots(session, chain, address), "computed": {"windows": windows, "unrealized": report["unrealized"],
                                                                                          "coverage": report["coverage"]},
             "style": wb.classify_style(raw), "token_phases": wb.token_phases(raw, now)[:5], "behavior_change": wb.behavior_change(raw, now),
             "anomalies": wb.anomalies(raw, now), "early_entries": await ee.wallet_entry_summary(session, chain, address),
             "stored_trades": len(raw), "limitations": ["numbers are computed from the stored trades; see coverage.history_complete"]}
    return json.loads(json.dumps(facts, default=str))


async def daily_facts(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = now - timedelta(hours=24)
    trades = await sm.recent_trades(session, 24 * 60)
    tokens = sm.aggregate_tokens(trades, min_trade_usd=50, cluster_min=3)[:10]
    signals = (await session.scalars(select(Signal).where(Signal.detected_at >= since).order_by(Signal.score.desc()).limit(10))).all()
    changes = (await session.scalars(select(TokenLifecycleEvent).where(TokenLifecycleEvent.at >= since, TokenLifecycleEvent.previous_stage.is_not(None))
                                     .order_by(TokenLifecycleEvent.at.desc()).limit(15))).all()
    health = [{k: h[k] for k in ("provider", "status", "success_rate_recent")} for h in await provider_health.combined(session)]
    facts = {"as_of": now, "window": "last 24 hours",
             "smart_money_tokens": [{k: t.get(k) for k in ("chain", "symbol", "address", "buyers", "smart_buyers", "kol_buyers", "sellers", "exits",
                                                           "buy_usd", "sell_usd", "net_usd", "level", "score")} for t in tokens],
             "signals": [signal_service.signal_dict(s) for s in signals],
             "lifecycle_changes": [token_intel.event_dict(e) for e in changes], "provider_health": health,
             "limitations": ["only stored smart-money trades are covered; no price, volume or liquidity series exists for the whole market"]}
    return json.loads(json.dumps(facts, default=str))


# ------------------------------------------------------------------ answering and checking

_NUMBER = re.compile(r"(?<![\w.])\$?-?\d[\d,]*\.?\d*%?")


def _numbers(text: str) -> set[str]:
    out = set()
    for raw in _NUMBER.findall(text):
        cleaned = raw.replace("$", "").replace(",", "").replace("%", "").rstrip(".")
        if cleaned in ("", "-"):
            continue
        out.add(cleaned)
    return out


def unsupported_numbers(answer: str, facts: dict[str, Any]) -> list[str]:
    """Numbers in the answer that cannot be found in the facts (exactly, or as the same value rounded / as a percentage)."""
    blob = json.dumps(facts, default=str)
    fact_values: set[float] = set()
    for raw in re.findall(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", blob):
        try:
            fact_values.add(float(raw))
        except ValueError:
            pass
    bad = []
    for number in sorted(_numbers(answer)):
        try:
            value = float(number)
        except ValueError:
            continue
        if abs(value) < 1 and "." not in number:                       # 0 is harmless
            continue
        if number in blob or any(_close(value, f) for f in fact_values):
            continue
        if re.fullmatch(r"(?:19|20)\d\d", number):                    # a year
            continue
        bad.append(number)
    return bad


def _close(a: float, b: float) -> bool:
    if a == b:
        return True
    for scale in (1, 100, 0.01, 1000, 0.001, 1e6, 1e-6):              # percent / thousands / millions renderings
        target = b * scale
        if target and abs(a - target) <= max(abs(target) * 0.006, 0.0051):
            return True
    return False


async def answer(client: LLMClient, question: str, facts: dict[str, Any], language: str = "en", max_chars: int = 24000) -> dict[str, Any]:
    facts = _clip(dict(facts), max_chars)
    prompt = (f"Language: {language}\n\nQUESTION:\n{question.strip()[:1000]}\n\nFACTS (JSON, the only allowed source):\n"
              f"{json.dumps(facts, default=str, ensure_ascii=False)}")
    text = (await client.complete(SYSTEM_PROMPT, prompt)).strip()
    if not text:
        raise AiError("the AI provider returned an empty answer")
    bad = unsupported_numbers(text, facts)
    warnings = []
    if bad:
        warnings.append("Some numbers in this answer do not appear in the data given to the model: " + ", ".join(bad[:10]) +
                        ". Do not rely on them.")
    if facts.get("truncated"):
        warnings.append("Long lists were shortened before analysis: " + ", ".join(facts["truncated"]))
    return {"answer": text, "grounded": not bad, "unsupported_numbers": bad, "warnings": warnings,
            "facts_summary": {"keys": sorted(k for k in facts if facts[k] not in (None, [], {})),
                              "missing": facts.get("missing") or facts.get("limitations") or []},
            "as_of": datetime.now(UTC)}


async def suggest_filters(client: LLMClient, goal: str, language: str = "en") -> dict[str, Any]:
    """Turn a plain-language goal into discovery filters. The model's JSON is VALIDATED; invalid parts are dropped and reported."""
    catalog = {k: {"type": t, "description": d} for k, (t, d) in df.FILTERS.items()}
    system = ("Translate the user's goal into token-discovery filters. Reply with ONE JSON object mapping filter names to values, "
              "using only names from the catalog, and nothing else. Never invent a filter.")
    text = await client.complete(system, f"CATALOG:\n{json.dumps(catalog)}\n\nGOAL:\n{goal.strip()[:500]}")
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise AiError("the model did not return filters")
    try:
        proposed = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise AiError("the model returned unreadable filters") from exc
    accepted: dict[str, Any] = {}
    rejected: dict[str, str] = {}
    for key, value in (proposed.items() if isinstance(proposed, dict) else []):
        try:
            accepted.update(df.normalize({key: value}))
        except ValueError as exc:
            rejected[str(key)] = str(exc)
    return {"filters": accepted, "rejected": rejected, "note": "Validated against the real filter catalog; apply them with GET /api/v1/tokens."}


# ------------------------------------------------------------------ usage limit (counted in the audit log)

async def questions_today(session: AsyncSession, username: str, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return await session.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.actor == username[:40], AuditLog.action == "ai_question", AuditLog.at >= start)) or 0


_ = intel  # re-exported for tests that patch the module
