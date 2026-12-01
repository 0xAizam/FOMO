"""The AI layer: off without a key, grounded in real facts, numbers checked, limits enforced. A fake model is used throughout."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.database.models import Signal, Wallet, WalletTrade
from app.services import ai_assistant as ai
from tests.unit.test_api_v1 import Env, make_settings, seed_trades, trade

TOK = "TokenA" + "1" * 36
PASSWORD = "correct horse battery"


class FakeLLM:
    def __init__(self, reply="The data is insufficient."):
        self.reply, self.calls = reply, []

    async def complete(self, system, user):
        self.calls.append((system, user))
        return self.reply(user) if callable(self.reply) else self.reply


# ---------------------------------------------------------------- number check and clipping

def test_numbers_present_in_the_facts_are_accepted_in_any_common_rendering():
    facts = {"net_usd": 12345.678, "win_rate": 0.5512, "buyers": 4, "price": 0.000123, "liq": 1_500_000}
    ok = "Net inflow was $12,345.68 with 4 buyers, a 55.1% win rate and liquidity of 1.5 million (1500000)."
    assert ai.unsupported_numbers(ok, facts) == []
    assert ai.unsupported_numbers("Price 0.000123 and 4 buyers", facts) == []


def test_invented_numbers_are_caught():
    facts = {"buyers": 4, "net_usd": 1000.0}
    bad = ai.unsupported_numbers("There were 9 buyers and net inflow of $98,765 - up 340%.", facts)
    assert set(bad) >= {"9", "98765", "340"} and "4" not in bad
    assert ai.unsupported_numbers("In 2026 there were 4 buyers.", facts) == []          # a year and a known number
    assert ai.unsupported_numbers("No numbers here, only words.", facts) == []


def test_clipping_shortens_the_longest_lists_and_says_so():
    facts = {"a": list(range(2000)), "b": [{"x": i} for i in range(30)], "small": [1, 2]}
    clipped = ai._clip(facts, 3000)
    assert len(json.dumps(clipped, default=str)) <= 3200 and len(clipped["a"]) < 2000 and clipped["small"] == [1, 2]
    assert "a" in clipped["truncated"]


async def test_answer_marks_ungrounded_replies_and_always_sends_the_rules_and_facts():
    llm = FakeLLM("Net inflow was 1000.0 across 4 buyers, a 777% gain.")
    result = await ai.answer(llm, "what happened?", {"net_usd": 1000.0, "buyers": 4, "missing": ["liquidity history"]})
    assert result["grounded"] is False and result["unsupported_numbers"] == ["777"] and result["warnings"]
    system, user = llm.calls[0]
    assert "ONLY the facts" in system and "never invent" in system and "insufficient" in system
    assert '"net_usd": 1000.0' in user and "what happened?" in user
    assert result["facts_summary"]["missing"] == ["liquidity history"]
    clean = await ai.answer(FakeLLM("Net inflow was 1000.0 across 4 buyers."), "q?", {"net_usd": 1000.0, "buyers": 4})
    assert clean["grounded"] is True and clean["warnings"] == []
    with pytest.raises(ai.AiError):
        await ai.answer(FakeLLM("   "), "q?", {})


async def test_suggested_filters_are_validated_against_the_real_catalog():
    llm = FakeLLM('Sure: {"min_liquidity_usd": 50000, "max_age_hours": "6", "exclude_flagged": true, "moon_probability": 0.9, "min_smart_level": "godlike"}')
    result = await ai.suggest_filters(llm, "fresh safe tokens")
    assert result["filters"] == {"min_liquidity_usd": 50000.0, "max_age_hours": 6.0, "exclude_flagged": True}
    assert set(result["rejected"]) == {"moon_probability", "min_smart_level"}
    with pytest.raises(ai.AiError):
        await ai.suggest_filters(FakeLLM("no json at all"), "x")
    with pytest.raises(ai.AiError):
        await ai.suggest_filters(FakeLLM("{broken"), "x")


# ---------------------------------------------------------------- the real client (HTTP mocked)

async def test_anthropic_client_sends_key_model_and_system_and_never_echoes_errors():
    seen = {}

    def handler(request):
        seen["headers"], seen["body"] = dict(request.headers), json.loads(request.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "hello "}, {"type": "text", "text": "world"}]})

    client = ai.AnthropicClient("sk-test-key", "claude-sonnet-5-5", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await client.complete("SYS", "USER") == "hello world"
    assert seen["headers"]["x-api-key"] == "sk-test-key" and seen["body"]["model"] == "claude-sonnet-5-5"
    assert seen["body"]["system"] == "SYS" and seen["body"]["temperature"] == 0 and seen["body"]["messages"][0]["content"] == "USER"

    def failing(request):
        return httpx.Response(401, json={"error": {"message": "invalid x-api-key sk-test-key"}})

    bad = ai.AnthropicClient("sk-test-key", "m", client=httpx.AsyncClient(transport=httpx.MockTransport(failing)))
    with pytest.raises(ai.AiError) as err:
        await bad.complete("s", "u")
    assert "sk-test-key" not in str(err.value) and "401" in str(err.value)


def test_without_a_key_the_layer_refuses_instead_of_pretending():
    with pytest.raises(ai.AiNotConfigured, match="ANTHROPIC_API_KEY"):
        ai.get_client(make_settings())
    assert isinstance(ai.get_client(make_settings(anthropic_api_key="k")), ai.AnthropicClient)


# ---------------------------------------------------------------- API

@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    environment.settings = make_settings(anthropic_api_key="test-key")
    environment.llm = FakeLLM()
    monkeypatch.setattr("app.api.v1.ai.get_settings", lambda: environment.settings)
    monkeypatch.setattr("app.api.v1.accounts.get_settings", lambda: environment.settings)
    monkeypatch.setattr(ai, "get_client", lambda settings: environment.llm if settings.anthropic_api_key else (_ for _ in ()).throw(
        ai.AiNotConfigured("The AI layer is off: set ANTHROPIC_API_KEY")))
    yield environment
    environment.close()


def seed(env, objs):
    async def go(session):
        session.add_all(objs)
        await session.commit()

    env.run(go)


def test_status_and_not_configured(env):
    client = env.client()
    on = client.get("/api/v1/ai/status").json()["data"]
    assert on["enabled"] is True and on["model"] and on["daily_limit"] is None          # the local owner is unlimited
    env.settings.anthropic_api_key = None
    assert client.get("/api/v1/ai/status").json()["data"]["enabled"] is False
    refused = client.post("/api/v1/ai/ask", json={"question": "anything?"})
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "ai_not_configured"
    assert env.llm.calls == []                                                          # no model access, no answer


def test_token_summary_uses_stored_facts_and_flags_inventions(env):
    seed_trades(env, [trade(TOK, f"W{i}" * 8, "buy", 600, 30 + i * 10, symbol="TKA") for i in range(3)])
    env.llm.reply = lambda user: "Three smart wallets bought; consensus level is strong with 4242 independent buyers."
    body = env.client().get(f"/api/v1/ai/token/{TOK}/summary").json()["data"]
    assert body["grounded"] is False and "4242" in body["unsupported_numbers"]          # the model invented a number
    user = env.llm.calls[0][1]
    assert TOK in user and '"independent_buyers": 3' in user and "liquidity / holder history" in user and "live=true" in user
    assert "gmgn token info" not in user                                                # stored-only: no live data was claimed


def test_ask_modes_and_errors(env):
    seed_trades(env, [trade(TOK, f"W{i}" * 8, "buy", 600, 30 + i * 10, symbol="TKA") for i in range(3)])
    seed(env, [Signal(signal_key="s", chain="sol", token_address=TOK, detected_at=datetime.now(UTC), level="strong", score=70,
                      independent_buyers=3, entry_price=0.01, status="pending", payload={"reasons": ["x"]})])
    client = env.client()
    market = client.post("/api/v1/ai/ask", json={"question": "what is hot today?", "language": "fa"}).json()["data"]
    assert market["answer"] and "smart_money_tokens" in env.llm.calls[-1][1] and "Language: fa" in env.llm.calls[-1][1]
    assert '"signals"' in env.llm.calls[-1][1]
    client.post("/api/v1/ai/ask", json={"question": "is it risky?", "token_address": TOK})
    assert "lifecycle" in env.llm.calls[-1][1]
    assert client.post("/api/v1/ai/ask", json={"question": "hi"}).status_code == 422                       # too short
    assert client.post("/api/v1/ai/ask", json={"question": "valid question", "token_address": "../x" * 10}).status_code == 422
    assert client.post("/api/v1/ai/ask", json={"question": "valid question", "wallet_address": "U" * 40}).status_code == 404

    def boom(user):
        raise ai.AiError("the AI provider answered HTTP 500")

    env.llm.reply = boom
    failed = client.post("/api/v1/ai/ask", json={"question": "what is hot today?"})
    assert failed.status_code == 502 and failed.json()["error"]["code"] == "provider_error"


def test_wallet_summary_carries_real_numbers(env):
    w = "WALLETAI" + "1" * 32
    now = datetime.now(UTC)
    rows = [Wallet(chain="sol", address=w, name="Whale AI")]
    for i in range(6):
        rows += [WalletTrade(trade_key=f"b{i}", chain="sol", wallet=w, token_address=f"T{i}" + "x" * 30, side="buy", token_amount=10, price_usd=10,
                             usd_value=100, fee_usd=0, traded_at=now - timedelta(hours=100 - i)),
                 WalletTrade(trade_key=f"s{i}", chain="sol", wallet=w, token_address=f"T{i}" + "x" * 30, side="sell", token_amount=10, price_usd=15,
                             usd_value=150, fee_usd=0, traded_at=now - timedelta(hours=90 - i))]
    seed(env, rows)
    env.llm.reply = "Realized profit is 300.0 over the stored trades."
    body = env.client().get(f"/api/v1/ai/wallet/{w}/summary").json()["data"]
    user = env.llm.calls[0][1]
    assert '"realized_pnl_usd": 300.0' in user and '"stored_trades": 12' in user and "Whale AI" in user
    assert body["grounded"] is True
    assert env.client().get("/api/v1/ai/wallet/" + "Z" * 40 + "/summary").status_code == 404


def test_daily_summary_and_suggest_filters_endpoints(env):
    seed_trades(env, [trade(TOK, f"W{i}" * 8, "buy", 600, 30 + i * 10, symbol="TKA") for i in range(3)])
    client = env.client()
    assert client.get("/api/v1/ai/daily-summary").json()["data"]["answer"]
    assert "smart_money_tokens" in env.llm.calls[-1][1] and "provider_health" in env.llm.calls[-1][1]
    env.llm.reply = '{"min_liquidity_usd": 20000, "bogus": 1}'
    sug = client.post("/api/v1/ai/suggest-filters", json={"goal": "liquid fresh tokens"}).json()["data"]
    assert sug["filters"] == {"min_liquidity_usd": 20000.0} and "bogus" in sug["rejected"]


def test_daily_allowance_per_plan_and_tenant_accounting(env):
    from app.services import accounts

    async def mk(session):
        await accounts.create_user(session, "alice", PASSWORD)

    env.run(mk)
    env.settings.ai_questions_per_day = 2
    client = env.client()
    headers = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}).json()["data"]["token"]}
    for _ in range(2):
        assert client.get("/api/v1/ai/daily-summary", headers=headers).status_code == 200
    limited = client.get("/api/v1/ai/daily-summary", headers=headers)
    assert limited.status_code == 429 and "Daily AI limit" in limited.json()["error"]["message"]
    status = client.get("/api/v1/ai/status", headers=headers).json()["data"]
    assert status["questions_today"] == 2 and status["daily_limit"] == 2
    usage = client.get("/api/v1/auth/usage", headers=headers).json()["data"]["items"]["ai_questions_per_day"]
    assert usage == {"used": 2, "limit": 2}
    assert client.get("/api/v1/ai/daily-summary").status_code == 200                      # the owner is not limited
