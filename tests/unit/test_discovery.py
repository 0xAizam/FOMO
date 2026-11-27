import httpx

from app.providers.public_markets import PublicMarkets, parse_gecko_pool
from app.services.discovery import build_ranking, merge_candidate, score_candidate

MINT = "8Cvy12PCoCH9z7cnoTVcuWxDm8NCapwY9UP2hEb1pump"


def row(**kwargs):
    base = {"chain": "sol", "address": MINT, "symbol": "1sol", "liquidity_usd": 50_000}
    base.update(kwargs)
    return base


def pool_with(*sources_rows):
    pool = {}
    for source, data, rank, size in sources_rows:
        merge_candidate(pool, data, source, rank, size)
    return pool


def test_quote_tokens_never_become_candidates():
    pool = {}
    merge_candidate(pool, row(address="So11111111111111111111111111111111111111112", symbol="SOL"), "hot_search")
    merge_candidate(pool, row(symbol="USDC"), "hot_search")
    assert pool == {}


def test_agreeing_sources_beat_a_single_source():
    single = pool_with(("gmgn_trending_5m", row(), 3, 30))
    multi = pool_with(
        ("gmgn_trending_5m", row(), 3, 30), ("hot_search", row(), 2, 30),
        ("gecko_trending", row(), 4, 20),
    )
    multi[next(iter(multi))]["smart_money"] = {
        "buyers": 4, "smart_buyers": 3, "kol_buyers": 1, "buy_usd": 3000, "level": "strong", "flags": [],
    }
    a = score_candidate(next(iter(single.values())))
    b = score_candidate(next(iter(multi.values())))
    assert b["heat"] > a["heat"] + 30
    assert "independent signals agree" in " ".join(b["reasons"])


def test_honeypot_and_rug_risk_are_punished():
    base = pool_with(("gmgn_trending_5m", row(), 1, 30), ("hot_search", row(), 1, 30))
    clean = score_candidate(next(iter(base.values())))
    risky = pool_with(
        ("gmgn_trending_5m", row(rug_ratio=0.6, is_wash_trading=True, bundler_rate=0.7), 1, 30),
        ("hot_search", row(), 1, 30),
    )
    risk = score_candidate(next(iter(risky.values())))
    assert risk["heat"] < clean["heat"] - 30
    assert any("rug" in f for f in risk["flags"]) and "wash trading" in risk["flags"]
    honey = pool_with(("gmgn_trending_5m", row(is_honeypot=True), 1, 30), ("hot_search", row(), 1, 30))
    result = score_candidate(next(iter(honey.values())))
    assert result["heat"] <= 10 and "HONEYPOT" in result["flags"]


def test_low_liquidity_and_paid_boost_flags():
    pool = pool_with(("dex_boost", row(liquidity_usd=900), 1, 10))
    result = score_candidate(next(iter(pool.values())), min_liquidity=5000)
    assert "paid promotion" in result["flags"]
    assert any(flag.startswith("low liquidity") for flag in result["flags"])


def test_first_source_wins_identity_later_fill_gaps():
    pool = {}
    merge_candidate(pool, row(market_cap_usd=1000, rug_ratio=0.1), "gmgn_trending_5m", 1, 10)
    merge_candidate(pool, row(market_cap_usd=9999, change_1h=5.0), "gecko_trending", 1, 10)
    candidate = next(iter(pool.values()))
    assert candidate["market_cap_usd"] == 1000 and candidate["change_1h"] == 5.0


def test_ranking_sorted_and_strips_internal_sources():
    pool = pool_with(("gmgn_trending_5m", row(), 1, 30), ("hot_search", row(), 1, 30))
    merge_candidate(pool, row(address="Other111", symbol="OTH"), "dex_boost", 1, 5)
    ranked = build_ranking(pool)
    assert ranked[0]["heat"] >= ranked[1]["heat"]
    assert isinstance(ranked[0]["sources"], list)


def test_parse_gecko_pool():
    pool = {
        "attributes": {
            "name": "FIONA / WETH", "base_token_price_usd": "0.0013", "market_cap_usd": None,
            "fdv_usd": "1328179.9", "reserve_in_usd": "92466.49",
            "price_change_percentage": {"m5": "4.7", "h1": "1.6", "h24": "-57.9"},
            "volume_usd": {"h1": "111496.8", "h24": "5100301.0"},
            "transactions": {"h1": {"buys": 217, "sells": 97}},
        },
        "relationships": {"base_token": {"data": {"id": "base_0xabc"}}},
    }
    parsed = parse_gecko_pool("base", pool, 2)
    assert parsed["address"] == "0xabc" and parsed["symbol"] == "FIONA"
    assert parsed["market_cap_usd"] == 1328179.9 and parsed["change_5m"] == 4.7 and parsed["rank"] == 2
    assert parse_gecko_pool("base", {"attributes": {}, "relationships": {}}, 1) is None


async def test_public_feeds_never_raise_on_http_errors():
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    markets = PublicMarkets(client=httpx.AsyncClient(transport=transport))
    assert await markets.gecko_trending("sol") == []
    assert await markets.dexscreener_boosted(["sol"]) == []


async def test_dexscreener_boost_enrichment():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token-boosts/top/v1"):
            return httpx.Response(200, json=[
                {"chainId": "solana", "tokenAddress": MINT},
                {"chainId": "elysium", "tokenAddress": "zzz"},
            ])
        return httpx.Response(200, json=[{
            "baseToken": {"address": MINT, "symbol": "1sol"}, "priceUsd": "0.01",
            "liquidity": {"usd": 12345}, "marketCap": 50000,
            "priceChange": {"h1": 3.0}, "volume": {"h24": 9000},
        }])

    markets = PublicMarkets(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    rows = await markets.dexscreener_boosted(["sol"])
    assert len(rows) == 1 and rows[0]["address"] == MINT and rows[0]["liquidity_usd"] == 12345


def test_chain_lists_split_gmgn_and_public_only():
    from app.config.settings import Settings

    s = Settings(_env_file=None, gmgn_chains="sol, robinhood, elysium, bogus")
    assert s.chain_list == ["sol", "robinhood", "elysium"]
    assert s.gmgn_chain_list == ["sol", "robinhood"]  # elysium is not a GMGN chain


async def test_nameless_stock_ticker_is_resolved_via_token_info():
    from app.services.discovery import resolve_unnamed_tickers

    class Client:
        calls = 0

        async def token_info(self, chain, address):
            Client.calls += 1
            return {"name": "SpaceX - Backpack Securities" if address == "Spcx" else "Doge Meme"}

    pool = {}
    merge_candidate(pool, {"chain": "sol", "address": "Spcx", "symbol": "SPCX"}, "gecko_trending", 1, 5)
    merge_candidate(pool, {"chain": "sol", "address": "Meme", "symbol": "NVDA"}, "gecko_trending", 2, 5)
    merge_candidate(pool, {"chain": "sol", "address": "Plain", "symbol": "WIF"}, "gecko_trending", 3, 5)

    class Snap:  # minimal in-memory stand-in for the snapshot table
        store = {}

    import app.services.discovery as discovery

    async def load(_session, key):
        return Snap.store.get(key), None

    async def save(_session, key, payload):
        Snap.store[key] = payload

    original = discovery.load_snapshot, discovery.save_snapshot
    discovery.load_snapshot, discovery.save_snapshot = load, save
    try:
        found = await resolve_unnamed_tickers(None, Client(), pool, set())
        assert found == {"spcx"} and Client.calls == 2  # WIF is not a stock ticker, no lookup
        await resolve_unnamed_tickers(None, Client(), pool, set())
        assert Client.calls == 2  # cached: never looked up twice
    finally:
        discovery.load_snapshot, discovery.save_snapshot = original
