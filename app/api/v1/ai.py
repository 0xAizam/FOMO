"""AI layer endpoints (/api/v1/ai): grounded answers, summaries and filter suggestions. Off unless ANTHROPIC_API_KEY is set."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.common import Access, ApiError, Principal, ok, require_access
from app.config.settings import get_settings
from app.database.session import get_session
from app.services import accounts, plans
from app.services import ai_assistant as ai
from app.services import wallet_intel as wi

router = APIRouter(prefix="/api/v1/ai", dependencies=[Access], tags=["ai"])
CHAIN = "^(auto|sol|bsc|base|eth|robinhood|arc|stable)$"
LANG = "^(en|fa)$"


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    token_address: str | None = Field(None, min_length=20, max_length=100, pattern="^[A-Za-z0-9]+$")
    wallet_address: str | None = Field(None, min_length=20, max_length=100, pattern="^[A-Za-z0-9]+$")
    chain: str = Field("auto", pattern=CHAIN)
    live: bool = False
    language: str = Field("en", pattern=LANG)


class GoalIn(BaseModel):
    goal: str = Field(min_length=3, max_length=500)
    language: str = Field("en", pattern=LANG)


async def _gate(session: AsyncSession, principal: Principal, request: Request, what: str):
    """The configured client, after checking the daily allowance (administrators and the owner are unlimited)."""
    settings = get_settings()
    try:
        client = ai.get_client(settings)
    except ai.AiNotConfigured as exc:
        raise ApiError(503, "ai_not_configured", str(exc)) from exc
    limit = plans.limit_for(principal, "ai_questions_per_day", settings)
    if limit is not None and await ai.questions_today(session, principal.label) >= limit:
        raise ApiError(429, "rate_limited", f"Daily AI limit reached ({limit} questions on the {principal.plan} plan).")
    await accounts.audit(session, principal.label, "ai_question", target=what[:100], ip=request.client.host if request.client else None)
    return client


async def _run(coro) -> dict[str, Any]:
    try:
        return await coro
    except ai.AiError as exc:
        raise ApiError(502, "provider_error", str(exc)) from exc


async def _live_report(address: str, chain: str):
    from app.api.v1.intelligence import _inspect

    return await _inspect(address, chain)


@router.get("/status", summary="Is the AI layer on, and how much of today's allowance is left")
async def status(principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    settings = get_settings()
    limit = plans.limit_for(principal, "ai_questions_per_day", settings)
    used = await ai.questions_today(session, principal.label)
    return ok({"enabled": bool(settings.anthropic_api_key), "model": settings.ai_model if settings.anthropic_api_key else None,
               "questions_today": used, "daily_limit": limit,
               "note": "Answers use only FOMO's own data and are checked for unsupported numbers; the layer is off without a key."})


@router.post("/ask", summary="Ask a question; answered only from FOMO's data about the token / wallet / market")
async def ask(body: AskIn, request: Request, principal: Principal = Depends(require_access), session: AsyncSession = Depends(get_session)):
    client = await _gate(session, principal, request, "ask")
    chain = None if body.chain == "auto" else body.chain
    try:
        if body.token_address:
            report = await _live_report(body.token_address, body.chain) if body.live else None
            facts = await ai.token_facts(session, chain, body.token_address, report)
        elif body.wallet_address:
            facts = await ai.wallet_facts(session, chain, body.wallet_address)
        else:
            facts = await ai.daily_facts(session)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    return ok(await _run(ai.answer(client, body.question, facts, body.language, get_settings().ai_max_facts_chars)), source="FOMO data + AI")


@router.get("/daily-summary", summary="Plain-language summary of the last 24 hours of stored smart-money activity")
async def daily_summary(request: Request, language: str = Query("en", pattern=LANG), principal: Principal = Depends(require_access),
                        session: AsyncSession = Depends(get_session)):
    client = await _gate(session, principal, request, "daily-summary")
    facts = await ai.daily_facts(session)
    question = "Summarise the last 24 hours for a trader: strongest smart-money tokens, signals, lifecycle changes and any data problems."
    return ok(await _run(ai.answer(client, question, facts, language, get_settings().ai_max_facts_chars)), source="FOMO data + AI")


@router.get("/token/{address}/summary", summary="Explain a token: what the data says about risk, smart money and lifecycle")
async def token_summary(address: str, request: Request, chain: str = Query("auto", pattern=CHAIN), live: bool = False,
                        language: str = Query("en", pattern=LANG), principal: Principal = Depends(require_access),
                        session: AsyncSession = Depends(get_session)):
    client = await _gate(session, principal, request, f"token:{address[:12]}")
    report = await _live_report(address, chain) if live else None
    try:
        facts = await ai.token_facts(session, None if chain == "auto" else chain, address, report)
    except ValueError as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    question = ("Explain this token using only the facts: lifecycle and why, smart-money activity and consensus, risk checks (list confirmed and "
                "potential ones, and what is unknown), and what data is missing.")
    return ok(await _run(ai.answer(client, question, facts, language, get_settings().ai_max_facts_chars)), source="FOMO data + AI")


@router.get("/wallet/{address}/summary", summary="Explain a wallet's behaviour and track record")
async def wallet_summary(address: str, request: Request, chain: str | None = Query(None, pattern="^(sol|bsc|base|eth|robinhood|arc|stable)$"),
                         language: str = Query("en", pattern=LANG), principal: Principal = Depends(require_access),
                         session: AsyncSession = Depends(get_session)):
    client = await _gate(session, principal, request, f"wallet:{address[:12]}")
    try:
        facts = await ai.wallet_facts(session, chain, address)
    except wi.AmbiguousWallet as exc:
        raise ApiError(422, "ambiguous_chain", str(exc)) from exc
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    question = ("Describe this wallet's trading style, performance (state if the data is incomplete), recent behaviour changes and anomalies, "
                "and its early-entry record.")
    return ok(await _run(ai.answer(client, question, facts, language, get_settings().ai_max_facts_chars)), source="FOMO data + AI")


@router.post("/suggest-filters", summary="Turn a goal into validated token-discovery filters")
async def suggest(body: GoalIn, request: Request, principal: Principal = Depends(require_access),
                  session: AsyncSession = Depends(get_session)):
    client = await _gate(session, principal, request, "suggest-filters")
    return ok(await _run(ai.suggest_filters(client, body.goal, body.language)), source="AI proposal validated against the filter catalog")
