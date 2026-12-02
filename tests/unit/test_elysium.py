"""Elysium without GMGN: trade parsing from the token's side, deduplicated storage, wallet profit with partial history,
Elyscan summaries -> holders / market cap / growth, swap-log decoding, and the API."""

from datetime import UTC, datetime, timedelta

import pytest

from app.config.settings import Settings
from app.providers.elysium import TOPIC_V2, TOPIC_V3, TOPIC_V4, ElysiumError, decode_swap
from app.services import chain_catalog
from app.services import elysium as ely
from tests.unit.test_api_v1 import Env

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
TOK = "0x" + "a" * 40
POOL = "0x" + "p" * 40
USDC = "0x" + "c" * 40


def raw(i, side, wallet, usd, amount, price, minutes_ago=10, token=TOK):
    a, b = (USDC, token) if side == "buy" else (token, USDC)
    return {"id": f"elysium_1_{i}", "tx_from_address": wallet, "block_timestamp": (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z"),
            "from_token_address": a, "to_token_address": b, "from_token_amount": str(usd if side == "buy" else amount),
            "to_token_amount": str(amount if side == "buy" else usd), "price_from_in_usd": "1" if side == "buy" else str(price),
            "price_to_in_usd": str(price) if side == "buy" else "1", "volume_in_usd": str(usd), "block_number": 100 + i, "tx_hash": f"0x{i}"}


def test_trade_is_read_from_the_token_side_and_anomalies_are_dropped():
    buy = ely.parse_trade(raw(1, "buy", "0xW", 200, 1000, 0.2), TOK, POOL, "FOO")
    assert buy["side"] == "buy" and buy["amount"] == 1000 and buy["price_usd"] == 0.2 and buy["wallet"] == "0xw"
    sell = ely.parse_trade(raw(2, "sell", "0xW", 150, 500, 0.3), TOK, POOL, "FOO")
    assert sell["side"] == "sell" and sell["amount"] == 500 and sell["price_usd"] == 0.3
    assert ely.parse_trade({**raw(3, "buy", "0xW", 1, 1, 1), "is_anomalous": True}, TOK, POOL, "FOO") is None
    assert ely.parse_trade(raw(4, "buy", "0xW", 1, 1, 1, token="0x" + "e" * 40), TOK, POOL, "FOO") is None   # another token's trade


def test_swap_logs_decode_amount_signs():
    def word(n):
        return format(n % (1 << 256), "064x")
    v3 = decode_swap({"topics": [TOPIC_V3], "address": POOL, "data": "0x" + word(-5) + word(7), "blockNumber": "0x10", "transactionHash": "0x1"})
    assert (v3["kind"], v3["amount0"], v3["amount1"], v3["block"]) == ("v3", -5, 7, 16)
    v2 = decode_swap({"topics": [TOPIC_V2], "address": POOL, "data": "0x" + word(10) + word(0) + word(0) + word(4), "blockNumber": "0x1"})
    assert (v2["amount0"], v2["amount1"]) == (10, -4)                    # 10 in, 4 of token1 out
    v4 = decode_swap({"topics": [TOPIC_V4, "0x" + "ab" * 32], "address": "0xmgr", "data": "0x" + word(3) + word(-2), "blockNumber": "0x1"})
    assert v4["pool"] == "0x" + "ab" * 32 and (v4["amount0"], v4["amount1"]) == (3, -2)
    assert decode_swap({"topics": ["0xdead"], "data": "0x"}) is None


class FakePublic:
    def __init__(self, trades, catalog):
        self.trades, self.catalog, self.calls = trades, catalog, 0

    async def gecko_trades(self, chain, pool, min_usd):
        self.calls += 1
        return self.trades

    async def gecko_catalog(self, chain):
        return self.catalog


class FakeEly:
    async def token(self, address):
        if address != TOK:
            raise ElysiumError("Invalid address.")
        return {"name": "Foo Token", "symbol": "FOO", "decimals": "18", "totalSupply": str(10 ** 6 * 10 ** 18), "holders": "1234"}

    async def head(self):
        return 15_000_000


CATALOG = [{"chain": "elysium", "address": TOK, "symbol": "FOO", "pool": POOL, "liquidity_usd": 50_000, "volume_usd": 9_000, "price_usd": 0.25},
           {"chain": "elysium", "address": "0x" + "b" * 40, "symbol": "BAR", "pool": None, "liquidity_usd": 9_000, "price_usd": 1.0}]


def test_trades_holders_profit_and_api(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    settings = Settings(gmgn_chains="sol,elysium")
    trades = [raw(1, "buy", "0xA", 200, 1000, 0.2), raw(2, "sell", "0xA", 300, 1000, 0.3),       # A: closed, +100
              raw(3, "buy", "0xB", 500, 2500, 0.2),                                               # B: holds 2500 at 0.25 -> +125
              raw(4, "sell", "0xC", 400, 1000, 0.4), raw(5, "buy", "0xC", 100, 500, 0.2)]          # C: sold more than seen bought
    public = FakePublic(trades, CATALOG)

    async def scenario(s):
        await chain_catalog.refresh(s, public, settings)
        first = await ely.refresh_trades(s, public, await ely.catalog_rows(s), now=NOW, spacing=0)
        again = await ely.refresh_trades(s, public, await ely.catalog_rows(s), now=NOW, spacing=0)
        assert first == {"pools": 1, "new": 5, "failed": 0} and again["new"] == 0 and public.calls == 2   # BAR has no pool: skipped

        oc = await ely.refresh_onchain(s, FakeEly(), await ely.catalog_rows(s), now=NOW - timedelta(hours=3))
        assert oc == {"tokens": 1, "failed": 1, "rpc_ok": True}

        book = await ely.wallet_book(s, 7, NOW, {TOK: 0.25})
        assert book["0xa"]["pnl_usd"] == pytest.approx(100) and book["0xa"]["closed"] == 1 and book["0xa"]["wins"] == 1
        assert book["0xb"]["pnl_usd"] == pytest.approx(125) and book["0xb"]["closed"] == 0
        assert book["0xc"]["partial"] == 1 and book["0xc"]["pnl_usd"] == pytest.approx(400 * 0.5 - 100)   # sale scaled to the 500 seen bought
        assert not any(w["qualifies"] for w in book.values())                                        # nobody has 5 closed positions yet

        listing = await ely.tokens(s, now=NOW)
        foo = next(t for t in listing["tokens"] if t["symbol"] == "FOO")
        assert foo["holders"] == 1234 and foo["name"] == "Foo Token"
        assert foo["market_cap_usd"] == pytest.approx(250_000) and foo["market_cap_source"].startswith("supply on Elysium")
        assert foo["flow_24h"]["buyers"] == 3 and foo["flow_24h"]["buy_usd"] == pytest.approx(800) and foo["flow_24h"]["net_usd"] == pytest.approx(100)
        assert foo["holders_change_24h"] == 0                                                         # one count so far, 3 hours old

        detail = await ely.token_detail(s, TOK, now=NOW)
        assert detail["top_buyers_24h"][0]["wallet"] == "0xb" and len(detail["recent_trades"]) == 5
        assert detail["holders_history"][0]["holders"] == 1234
        assert await ely.token_detail(s, "0x" + "9" * 40, now=NOW) is None
        st = await ely.status(s)
        assert st["stored_trades"] == 5 and st["rpc_head"] == 15_000_000

    env.run(scenario)
    from fastapi.testclient import TestClient

    from app.api.main import app
    client = TestClient(app)
    assert client.get("/api/v1/chains/elysium/tokens").status_code == 200
    assert client.get("/api/v1/chains/elysium/traders").json()["data"]["wallets"] >= 3
    assert client.get(f"/api/v1/chains/elysium/tokens/{TOK}").status_code == 200
    assert client.get("/api/v1/chains/elysium/tokens/0x" + "9" * 40).status_code == 404


class Throttled:
    def __init__(self):
        self.calls = 0

    async def gecko_trades(self, chain, pool, min_usd):
        self.calls += 1
        return None


def test_a_throttled_feed_stops_the_pass_and_unread_pools_go_first_next_time(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    rows = [{"chain": "elysium", "address": f"0x{i:040x}", "symbol": f"T{i}", "pool": f"0xp{i}", "liquidity_usd": 9000, "volume_usd": 100 - i} for i in range(6)]

    async def scenario(s):
        feed = Throttled()
        out = await ely.refresh_trades(s, feed, rows, now=NOW, spacing=0, per_pass=4)
        assert out == {"pools": 0, "new": 0, "failed": 2} and feed.calls == 2
        ok = FakePublic([], [])
        await ely.refresh_trades(s, ok, rows, now=NOW, spacing=0, per_pass=4)       # reads 4 pools, records when
        seen = []

        class Spy(FakePublic):
            async def gecko_trades(self, chain, pool, min_usd):
                seen.append(pool)
                return []
        await ely.refresh_trades(s, Spy([], []), rows, now=NOW + timedelta(minutes=10), spacing=0, per_pass=2)
        assert seen == ["0xp4", "0xp5"]                                              # the two never read go first

    env.run(scenario)


def test_inspector_builds_an_elysium_report_without_gmgn(monkeypatch):
    import asyncio

    from app.providers import elysium as ely_provider
    from app.providers import public_markets as pm
    from app.services import inspector

    async def pools(self, chain, address):
        return [{"address": address, "symbol": "ELY", "pool": "0xpool", "dex": "montra", "price_usd": 0.5, "market_cap_usd": None,
                 "liquidity_usd": 40_000, "volume_usd": 9_000, "buys_24h": 10, "sells_24h": 4, "change_5m": 1.0, "change_1h": -2.0}]

    async def token(self, address):
        return {"name": "Ely", "symbol": "ELY", "decimals": "18", "totalSupply": str(2 * 10 ** 6 * 10 ** 18), "holders": "455"}

    async def is_ely(address):
        return True

    monkeypatch.setattr(pm.PublicMarkets, "gecko_token_pools", pools)
    monkeypatch.setattr(ely_provider.ElysiumClient, "token", token)
    monkeypatch.setattr(inspector, "_is_elysium", is_ely)
    settings = Settings(_env_file=None, elyscan_api_key="test-key")
    r = asyncio.run(inspector.inspect_token(None, settings, "0x" + "4" * 40))
    assert r["chain"] == "elysium" and r["holder_count"] == 455 and r["market_cap_usd"] == 1_000_000 and r["liquidity_usd"] == 40_000
    assert r["verdict"]["level"] in ("caution", "danger") and "no GMGN security scan" in r["verdict"]["reasons"][0]
    assert r["holders"] is None and r["pools"][0]["dex"] == "montra"
