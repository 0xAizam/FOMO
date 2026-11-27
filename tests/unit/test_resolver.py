import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Base
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.providers.public_markets import PublicMarkets
from app.services import inspector, watchlist_service
from app.services.inspector import inspect_token, resolve_token
from app.telegram.bot import TelegramHub
from tests.unit.test_inspector import EVM, SETTINGS, FakeClient
from tests.unit.test_telegram_hub import Conversation, settings

HADES = "0x923d915ddf0fe60c04addac68e13f0d5af03164f"


def dex_response(*pairs):
    return httpx.MockTransport(lambda request: httpx.Response(200, json={"pairs": list(pairs)}))


def pair(chain, address, symbol, liquidity):
    return {"chainId": chain, "baseToken": {"address": address, "symbol": symbol, "name": symbol},
            "liquidity": {"usd": liquidity}}


async def test_find_token_picks_the_deepest_pool_on_the_right_token(real_find_token):
    transport = dex_response(
        pair("robinhood", HADES, "HADES", 88.0),
        pair("robinhood", HADES, "HADES", 29_000.0),
        pair("bsc", "0xother", "NOPE", 999_999.0),       # a different token: ignored
        pair("mars", HADES, "HADES", 5.0),               # unknown network: ignored
    )
    markets = PublicMarkets(client=httpx.AsyncClient(transport=transport))
    found = await real_find_token(markets, HADES.upper().replace("0X", "0x"))
    assert found["chain"] == "robinhood" and found["symbol"] == "HADES" and found["liquidity_usd"] == 29_000.0
    empty = PublicMarkets(client=httpx.AsyncClient(transport=dex_response()))
    assert await real_find_token(empty, HADES) is None
    broken = PublicMarkets(client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert await real_find_token(broken, HADES) is None  # never raises


async def test_resolve_rejects_garbage():
    assert await resolve_token("hello") is None


async def test_chain_detection_uses_the_free_lookup_first(monkeypatch):
    inspector._cache.clear()

    async def fake_find(self, address):
        return {"chain": "robinhood", "address": address, "symbol": "TKN"}

    monkeypatch.setattr(PublicMarkets, "find_token", fake_find)
    client = FakeClient(known_chain="robinhood", holders=[])
    settings_all = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,bsc,base,robinhood")
    report = await inspect_token(client, settings_all, EVM)
    assert report["chain"] == "robinhood" and client.info_calls == ["robinhood"]  # one GMGN call, not four


async def test_rate_limit_is_reported_not_disguised_as_token_not_found():
    inspector._cache.clear()

    class Limited(GmgnClient):
        async def token_info(self, chain, address):
            raise GmgnProviderError("GMGN rate limit active: wait 16s")

    with pytest.raises(GmgnProviderError, match="rate limit"):
        await inspect_token(Limited(auto_install=False), SETTINGS, EVM)


def test_watchlist_accepts_chain_auto_and_new_networks(monkeypatch, tmp_path):
    """Uses its own temp database: it must never touch the real fomo.db."""
    import asyncio

    from app.api.main import app
    from app.database.session import get_session

    async def fake_resolve(address):
        return {"chain": "robinhood", "address": address, "symbol": "HADES"} if address == HADES else None

    monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")

    async def create():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create())
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override
    try:
        client = TestClient(app)  # no `with`: the app's startup (real database) is skipped
        added = client.post("/watchlist", params={"chain": "auto", "address": HADES})
        assert added.status_code == 201 and added.json()["chain"] == "robinhood" and added.json()["symbol"] == "HADES"
        assert client.post("/watchlist", params={"chain": "auto", "address": "0x" + "1" * 40}).status_code == 404
        assert [w["symbol"] for w in client.get("/watchlist").json()] == ["HADES"]
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


async def test_telegram_watch_resolves_without_a_full_inspection(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"), factory)

    async def fake_resolve(address):
        return {"chain": "robinhood", "address": address, "symbol": "HADES"}

    async def must_not_inspect(*a, **k):
        raise AssertionError("/watch must not trigger the heavy inspection")

    monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    monkeypatch.setattr(inspector, "inspect_token", must_not_inspect)
    chat = Conversation(monkeypatch, hub)
    assert "added to the watchlist" in await chat.say("boss_user", f"/watch {HADES}")
    async with factory() as session:
        items = await watchlist_service.list_items(session)
    assert [(i.chain, i.address) for i in items] == [("robinhood", HADES)]
    await engine.dispose()
