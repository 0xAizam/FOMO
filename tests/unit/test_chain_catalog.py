"""Complete token list for Elysium: pool parsing (the token is the non-major side), one row per token, failed fetches keep the old list."""

from app.config.settings import Settings
from app.providers.public_markets import parse_gecko_pool_subject
from app.services import chain_catalog
from tests.unit.test_api_v1 import Env


def pool(name, base, quote, liq, price_base="1", price_quote="2"):
    return {"attributes": {"name": name, "reserve_in_usd": str(liq), "base_token_price_usd": price_base, "quote_token_price_usd": price_quote,
                           "volume_usd": {"h24": "10"}, "price_change_percentage": {}},
            "relationships": {"base_token": {"data": {"id": f"elysium_{base}"}}, "quote_token": {"data": {"id": f"elysium_{quote}"}}}}


def test_subject_is_the_non_major_side_and_priced_from_that_side():
    row = parse_gecko_pool_subject("elysium", pool("USDC / FOO 0.3%", "0xusdc", "0xfoo", 100, price_quote="0.5"), 1)
    assert row["address"] == "0xfoo" and row["symbol"] == "FOO" and row["price_usd"] == 0.5
    row = parse_gecko_pool_subject("elysium", pool("BAR / HYPE", "0xbar", "0xhype", 50, price_base="3"), 2)
    assert row["address"] == "0xbar" and row["price_usd"] == 3.0
    assert parse_gecko_pool_subject("elysium", pool("USDC / WHYPE", "0xusdc", "0xwhype", 9), 3) is None   # two majors: nothing to follow


class FakePublic:
    def __init__(self, rows):
        self.rows = rows

    async def gecko_catalog(self, chain):
        return self.rows


def test_refresh_keeps_old_list_on_failure_and_marks_only_later_tokens_new(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    settings = Settings(gmgn_chains="sol,elysium")
    assert chain_catalog.catalog_chains(settings) == ["elysium"]
    first = [{"chain": "elysium", "address": "0xa", "symbol": "A", "liquidity_usd": 10}]
    both = first + [{"chain": "elysium", "address": "0xb", "symbol": "B", "liquidity_usd": 50}]

    async def scenario(s):
        assert await chain_catalog.refresh(s, FakePublic(first), settings) == {"elysium": 1}
        assert (await chain_catalog.tokens(s, "elysium"))["tokens"][0]["first_seen"] is None      # first run: cannot tell what is new
        await chain_catalog.refresh(s, FakePublic(both), settings)
        data = await chain_catalog.tokens(s, "elysium")
        assert [t["symbol"] for t in data["tokens"]] == ["A", "B"] and data["tokens"][1]["first_seen"]
        await chain_catalog.refresh(s, FakePublic([]), settings)                                  # failed fetch: nothing lost
        assert (await chain_catalog.tokens(s, "elysium"))["total"] == 2
        assert (await chain_catalog.tokens(s, "elysium", min_liquidity=20))["total"] == 1
        assert (await chain_catalog.tokens(s, "elysium", query="a"))["tokens"][0]["symbol"] == "A"

    env.run(scenario)


def test_tokens_present_at_the_first_run_never_become_new(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    settings = Settings(gmgn_chains="sol,elysium")
    rows = [{"chain": "elysium", "address": "0xa", "symbol": "A", "liquidity_usd": 10}]

    async def scenario(s):
        await chain_catalog.refresh(s, FakePublic(rows), settings)
        await chain_catalog.refresh(s, FakePublic([dict(r) for r in rows]), settings)
        assert (await chain_catalog.tokens(s, "elysium"))["tokens"][0]["first_seen"] is None

    env.run(scenario)
