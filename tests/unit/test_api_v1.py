"""/api/v1: envelope, pagination, validation, authentication, history queries, error hygiene."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.main import app
from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import Alert
from app.database.session import get_session
from app.services import inspector
from app.services import smart_money as sm

NOW = datetime.now(UTC)
SOL1, SOL2, STOCK = "SolTokenAAA" + "1" * 30, "SolTokenBBB" + "2" * 30, "0x" + "5" * 40


def make_settings(**kw) -> Settings:
    return Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", **kw)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.url = f"sqlite+aiosqlite:///{tmp_path / 'v1.db'}"
        asyncio.run(ensure_schema(self.url, backup=False))  # the schema comes from the migrations
        self.engine = create_async_engine(self.url)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async def override():
            async with self.factory() as session:
                yield session

        app.dependency_overrides[get_session] = override
        self.use(make_settings())

    def use(self, settings: Settings) -> None:
        for target in ("app.api.v1.common.get_settings", "app.api.v1.routes.get_settings",
                       "app.api.v1.wallets.get_settings", "app.services.smart_money.get_settings"):
            self.monkeypatch.setattr(target, lambda s=settings: s)

    def run(self, coroutine):
        async def wrapper():
            async with self.factory() as session:
                return await coroutine(session)

        return asyncio.run(wrapper())

    def client(self, **kw) -> TestClient:
        return TestClient(app, **kw)  # no `with`: the app's own startup (real database) is skipped

    def close(self) -> None:
        app.dependency_overrides.clear()
        asyncio.run(self.engine.dispose())


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def trade(token, wallet, side="buy", usd=500.0, minutes_ago=30, chain="sol", symbol=None, key=None):
    return {
        "trade_key": key or f"{chain}:{token}:{wallet}:{side}:{minutes_ago}", "chain": chain, "source": "smartmoney",
        "wallet": wallet, "wallet_name": None, "wallet_tags": ["smart_degen"], "side": side,
        "token_address": token, "token_symbol": symbol or token[:5], "launchpad": None, "amount_usd": usd,
        "price_usd": 0.01, "buy_cost_usd": 0.0, "is_open_or_close": 0, "tx_hash": "tx",
        "traded_at": NOW - timedelta(minutes=minutes_ago),
    }


def seed_trades(env, rows):
    async def go(session):
        await sm.ingest_trades(session, rows)
        await session.commit()

    env.run(go)


# ------------------------------------------------------------------ envelope / validation / errors

def test_health_uses_the_envelope(env):
    body = env.client().get("/api/v1/health").json()
    assert body["error"] is None and body["meta"]["generated_at"]
    data = body["data"]
    assert {"status", "schema", "providers", "data_freshness", "history", "chains"} <= set(data)
    assert data["history"]["smart_money_retention"] == "forever"
    assert any(p["name"] == "gmgn" and "shared" in p["note"] for p in data["providers"])


def test_validation_errors_are_enveloped_and_specific(env):
    client = env.client()
    bad = client.get("/api/v1/tokens", params={"limit": 0, "chain": "mars"})
    body = bad.json()
    assert bad.status_code == 422 and body["data"] is None and body["error"]["code"] == "validation_error"
    assert {d["field"] for d in body["error"]["details"]} >= {"limit", "chain"}
    assert client.get("/api/v1/smart-money/events", params={"since": "yesterday"}).json()["error"]["code"] == "validation_error"
    assert client.get("/api/v1/smart-money", params={"window": "3d"}).status_code == 422


def test_legacy_routes_keep_their_original_format(env):
    client = env.client()
    assert client.get("/api/does-not-exist").json() == {"detail": "Not Found"}
    legacy = client.get("/watchlist")
    assert legacy.status_code == 200 and isinstance(legacy.json(), list)  # not enveloped


def test_unexpected_errors_never_leak_internals(env):
    async def boom():
        raise RuntimeError(r"secret C:\Users\x\.env token=abc123")
        yield

    app.dependency_overrides[get_session] = boom
    response = env.client(raise_server_exceptions=False).get("/api/v1/alerts")
    text = response.text
    assert response.status_code == 500 and response.json()["error"]["code"] == "internal_error"
    assert "secret" not in text and "abc123" not in text and ".env" not in text


# ------------------------------------------------------------------ authentication

def test_loopback_only_when_no_keys_are_configured(env):
    assert env.client().get("/api/v1/alerts").status_code == 200  # local request
    remote = env.client(client=("10.0.0.5", 5000)).get("/api/v1/alerts")
    assert remote.status_code == 403 and remote.json()["error"]["code"] == "api_key_required"


def test_api_keys_are_enforced_when_configured(env):
    digest = hashlib.sha256(b"hashed-secret").hexdigest()
    env.use(make_settings(api_auth_keys=f"plain-secret, sha256:{digest}"))
    client = env.client(client=("10.0.0.5", 5000))  # a remote caller is fine WITH a key
    assert client.get("/api/v1/alerts").json()["error"]["code"] == "unauthorized"
    assert client.get("/api/v1/alerts", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/v1/alerts", headers={"Authorization": "Bearer plain-secret"}).status_code == 200
    assert client.get("/api/v1/alerts", headers={"X-API-Key": "plain-secret"}).status_code == 200
    assert client.get("/api/v1/alerts", headers={"Authorization": "Bearer hashed-secret"}).status_code == 200
    # even a local caller needs the key once keys exist
    assert env.client().get("/api/v1/alerts").status_code == 401


# ------------------------------------------------------------------ tokens

def hot_row(symbol, chain="sol", heat=50, liq=20_000, mc=100_000, status="ok", address=None):
    return {"symbol": symbol, "chain": chain, "address": address or f"addr-{symbol}", "heat": heat,
            "liquidity_usd": liq, "market_cap_usd": mc, "security_status": status, "flags": []}


def test_tokens_filtering_sorting_and_pagination(env):
    rows = [hot_row("AAA", heat=90, mc=1_000_000), hot_row("BBB", chain="bsc", heat=70, mc=None),
            hot_row("CCC", heat=40, liq=1_000), hot_row("DDD", heat=60, status="unverified"),
            hot_row("EEE", heat=80, mc=500_000)]

    async def go(session):
        await sm.save_snapshot(session, "hot_tokens", rows)

    env.run(go)
    client = env.client()

    def symbols(**params):
        return [r["symbol"] for r in client.get("/api/v1/tokens", params=params).json()["data"]]

    assert symbols() == ["AAA", "EEE", "BBB", "DDD", "CCC"]
    assert symbols(chain="bsc") == ["BBB"] and symbols(min_heat=65) == ["AAA", "EEE", "BBB"]
    assert symbols(min_liquidity_usd=5000) == ["AAA", "EEE", "BBB", "DDD"]
    assert symbols(verified_only="true") == ["AAA", "EEE", "BBB", "CCC"] and symbols(q="ddd") == ["DDD"]
    assert symbols(sort="market_cap_usd") == ["AAA", "EEE", "CCC", "DDD", "BBB"]  # missing market cap is last
    assert symbols(sort="market_cap_usd", order="asc")[-1] == "BBB"
    page = client.get("/api/v1/tokens", params={"limit": 2, "offset": 2}).json()
    assert [r["symbol"] for r in page["data"]] == ["BBB", "DDD"]
    assert page["meta"]["pagination"] == {"limit": 2, "offset": 2, "total": 5, "returned": 2, "has_more": True}
    assert page["meta"]["age_seconds"] is not None and "gmgn" in page["meta"]["source"]
    last = client.get("/api/v1/tokens", params={"limit": 2, "offset": 4}).json()["meta"]["pagination"]
    assert last["has_more"] is False and last["returned"] == 1


# ------------------------------------------------------------------ smart money history

def test_smart_money_windows_cover_the_stored_history(env):
    seed_trades(env, [trade(SOL1, "w1", minutes_ago=30), trade(SOL1, "w2", minutes_ago=120),
                      trade(SOL2, "w3", minutes_ago=60 * 24 * 10)])
    client = env.client()

    def tokens(window):
        return {r["address"]: r["buy_count"] for r in client.get("/api/v1/smart-money", params={"window": window}).json()["data"]}

    assert tokens("1h") == {SOL1: 1} and tokens("24h") == {SOL1: 2} and tokens("30d") == {SOL1: 2, SOL2: 1}
    meta = client.get("/api/v1/smart-money", params={"window": "30d"}).json()["meta"]
    assert meta["window"] == "30d" and meta["history_starts_at"] and "history_starts_at" in meta["note"]


def test_events_are_filterable_paginated_and_permanent(env):
    seed_trades(env, [trade(SOL1, "w1", usd=900, minutes_ago=10), trade(SOL1, "w2", side="sell", usd=300, minutes_ago=20),
                      trade(SOL2, "w1", usd=50, minutes_ago=30), trade(SOL1, "w3", usd=700, minutes_ago=60 * 24 * 40)])
    client = env.client()
    get = lambda **p: client.get("/api/v1/smart-money/events", params=p).json()  # noqa: E731
    everything = get(limit=2)
    assert everything["meta"]["pagination"]["total"] == 4 and len(everything["data"]) == 2
    assert [e["wallet"] for e in everything["data"]] == ["w1", "w2"]  # newest first
    assert get(token=SOL1)["meta"]["pagination"]["total"] == 3 and get(token=SOL1.upper())["meta"]["pagination"]["total"] == 3
    assert [e["side"] for e in get(side="sell")["data"]] == ["sell"] and get(wallet="W1")["meta"]["pagination"]["total"] == 2
    assert get(min_usd=600)["meta"]["pagination"]["total"] == 2
    since = (NOW - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    assert get(since=since)["meta"]["pagination"]["total"] == 3  # the 40-day-old trade is excluded...
    assert get()["meta"]["pagination"]["total"] == 4  # ...but it is still stored (no 48h pruning)
    assert get(offset=3)["meta"]["pagination"]["has_more"] is False


def test_hidden_tokens_are_excluded_unless_asked_for(env):
    seed_trades(env, [trade(SOL1, "w1"), trade(STOCK, "w1", chain="robinhood", symbol="NVDA", key="stock-trade"),
                      trade(SOL2, "w9", key="scam-trade")])

    async def go(session):
        await sm.save_snapshot(session, "security_cache", {
            f"sol:{SOL2}": {"status": "blocked", "reasons": ["honeypot"], "ts": datetime.now(UTC).timestamp()}})

    env.run(go)
    client = env.client()
    tokens = lambda **p: {e["token_address"] for e in client.get("/api/v1/smart-money/events", params=p).json()["data"]}  # noqa: E731
    assert tokens() == {SOL1}
    assert tokens(include_hidden="true") == {SOL1, STOCK, SOL2}


# ------------------------------------------------------------------ alerts + watchlists

def test_alert_history(env):
    async def go(session):
        for i, kind in enumerate(["GMGN_HOT_TOKEN", "GMGN_SMART_MONEY", "GMGN_HOT_TOKEN"]):
            session.add(Alert(alert_type=kind, event_key=f"e{i}", payload={"text": f"alert {i}"},
                              created_at=NOW - timedelta(minutes=10 - i)))
        await session.commit()

    env.run(go)
    client = env.client()
    body = client.get("/api/v1/alerts", params={"limit": 2}).json()
    assert [a["payload"]["text"] for a in body["data"]] == ["alert 2", "alert 1"]
    assert body["meta"]["pagination"]["total"] == 3 and body["meta"]["pagination"]["has_more"] is True
    only = client.get("/api/v1/alerts", params={"type": "gmgn_smart_money"}).json()
    assert only["meta"]["pagination"]["total"] == 1 and only["data"][0]["type"] == "GMGN_SMART_MONEY"


def test_watchlist_add_list_remove(env):
    async def fake_resolve(address):
        return {"chain": "robinhood", "address": address, "symbol": "HADES"} if address.startswith("0xhades") else None

    env.monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    client = env.client()
    address = "0xhades" + "a" * 35
    created = client.post("/api/v1/watchlists/items", params={"address": address})
    assert created.status_code == 201 and created.json()["data"]["chain"] == "robinhood"
    missing = client.post("/api/v1/watchlists/items", params={"address": "0x" + "9" * 40})
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    listed = client.get("/api/v1/watchlists").json()
    assert [i["symbol"] for i in listed["data"]] == ["HADES"] and listed["meta"]["list"] == "default"
    assert client.delete(f"/api/v1/watchlists/items/robinhood/{address}").json()["data"] == {"removed": True}
    gone = client.delete(f"/api/v1/watchlists/items/robinhood/{address}")
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "not_found"


def test_token_risk_reports_provider_problems_clearly(env):
    client = env.client()
    env.use(make_settings(gmgn_enabled=False))
    off = client.get("/api/v1/tokens/" + SOL1 + "/risk")
    assert off.status_code == 503 and off.json()["error"]["code"] == "provider_unavailable"

    env.use(make_settings(gmgn_enabled=True))
    from app.providers.gmgn import GmgnProviderError

    async def limited(client_, settings, address, chain=None, **kw):
        raise GmgnProviderError("GMGN rate limit active: wait 20s")

    env.monkeypatch.setattr(inspector, "inspect_token", limited)
    assert client.get("/api/v1/tokens/" + SOL1 + "/risk").json()["error"]["code"] == "rate_limited"

    async def fine(client_, settings, address, chain=None, **kw):
        return {"chain": "sol", "address": address, "symbol": "X", "verdict": {"level": "caution"}, "gate": {"status": "ok"},
                "security": {}, "holder_count": 10, "holders": None}

    env.monkeypatch.setattr(inspector, "inspect_token", fine)
    data = client.get("/api/v1/tokens/" + SOL1 + "/risk").json()["data"]
    assert data["holder_risk"] is None and any("never that the token is safe" in x for x in data["limitations"])
    assert any("No holder list" in x for x in data["limitations"])


def test_thousands_of_blocked_tokens_do_not_break_the_events_query(env):
    """Regression: a chain of OR terms hit SQLite's expression-depth limit (1000) on real data."""
    seed_trades(env, [trade(SOL1, "w1"), trade(SOL2, "w2", key="blocked-trade")])
    now = datetime.now(UTC).timestamp()
    cache = {f"sol:Filler{i:05d}" + "x" * 20: {"status": "blocked", "reasons": ["honeypot"], "ts": now} for i in range(1500)}
    cache[f"sol:{SOL2}"] = {"status": "blocked", "reasons": ["honeypot"], "ts": now}
    cache["bsc:0xAbCdEf" + "0" * 34] = {"status": "blocked", "reasons": ["honeypot"], "ts": now}

    async def go(session):
        await sm.save_snapshot(session, "security_cache", cache)

    env.run(go)
    response = env.client().get("/api/v1/smart-money/events")
    assert response.status_code == 200
    assert {e["token_address"] for e in response.json()["data"]} == {SOL1}


def test_blocked_evm_addresses_match_regardless_of_case(env):
    evm = "0xAbCdEf" + "1" * 34
    seed_trades(env, [trade(evm, "w1", chain="bsc", key="evm-trade"), trade(SOL1, "w2")])

    async def go(session):
        await sm.save_snapshot(session, "security_cache", {
            f"bsc:{evm.lower()}": {"status": "blocked", "reasons": ["honeypot"], "ts": datetime.now(UTC).timestamp()}})

    env.run(go)
    got = {e["token_address"] for e in env.client().get("/api/v1/smart-money/events").json()["data"]}
    assert got == {SOL1}
