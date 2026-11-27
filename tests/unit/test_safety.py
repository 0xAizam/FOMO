import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Base
from app.providers.gmgn import GmgnClient
from app.services import smart_money as sm
from app.services.discovery import merge_candidate, refresh_discovery
from app.services.safety import SafetyChecker, evaluate, normalize_security

SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,bsc")
GOOD = {"is_honeypot": False, "rug_ratio": 0.02, "liquidity_usd": 50_000}


def verdict(chain="sol", **fields):
    return evaluate(chain, {**GOOD, **fields}, SETTINGS)


def test_clean_token_is_ok():
    assert verdict().status == "ok"


@pytest.mark.parametrize("fields,expected", [
    ({"is_honeypot": True}, "honeypot"),
    ({"is_honeypot": "yes"}, "honeypot"),
    ({"honeypot": 1}, "honeypot"),
    ({"can_not_sell": 1}, "honeypot"),
    ({"is_blacklist": True}, "blacklist"),
    ({"sell_tax": "0.25"}, "sell tax"),
    ({"buy_tax": "30"}, "buy tax"),          # percent form
    ({"rug_ratio": 0.45}, "rug risk"),
    ({"is_wash_trading": True}, "wash trading"),
    ({"renounced_mint": False}, "mint authority"),
    ({"renounced_freeze_account": 0}, "freeze authority"),
    ({"top10_holder_rate": "0.62"}, "top10"),
    ({"bundler_rate": 0.8}, "bundlers"),
    ({"sniper_count": 99}, "snipers"),
    ({"liquidity_usd": 900}, "liquidity"),
])
def test_hard_stops(fields, expected):
    result = verdict(**fields)
    assert result.status == "blocked" and any(expected in r for r in result.reasons)


def test_small_tax_and_non_sol_renounce_flags_are_fine():
    assert verdict(buy_tax="0.03", sell_tax="0.05").status == "ok"
    assert verdict(chain="bsc", renounced_mint=False).status == "ok"  # SOL-only fields


def test_no_security_data_is_unverified_not_ok():
    assert evaluate("sol", {"liquidity_usd": 50_000}, SETTINGS).status == "unverified"


def test_normalize_security_maps_gmgn_fields():
    out = normalize_security({"honeypot": 0, "buy_tax": "0.02", "top_10_holder_rate": "0.3", "is_honeypot": None})
    assert out == {"honeypot": 0, "buy_tax": "0.02", "top10_holder_rate": "0.3"}


class FakeClient(GmgnClient):
    def __init__(self, payloads):
        super().__init__(auto_install=False)
        self.payloads, self.calls = payloads, 0

    async def token_security(self, chain, address):
        self.calls += 1
        return self.payloads[address]

    async def market_trending(self, *a, **k):
        return []

    async def market_trenches(self, *a, **k):
        return {}

    async def market_hot_searches(self, *a, **k):
        return []


SAFE = {"honeypot": 0, "buy_tax": "0", "sell_tax": "0", "renounced_mint": True,
        "renounced_freeze_account": True, "top_10_holder_rate": "0.1"}
TRAP = {"honeypot": 1, "buy_tax": "0", "sell_tax": "0.5"}


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def test_checker_verifies_blocks_caches_and_respects_budget(session):
    client = FakeClient({"Safe": SAFE, "Trap": TRAP, "Extra": SAFE})
    checker = SafetyChecker(session, SETTINGS, client, lookups=2)
    await checker.load()
    base = {"chain": "sol", "liquidity_usd": 40_000}
    assert (await checker.check({**base, "address": "Safe"})).status == "ok"
    trap = await checker.check({**base, "address": "Trap"})
    assert trap.status == "blocked" and "honeypot" in trap.reasons
    assert (await checker.check({**base, "address": "Extra"})).status == "unverified"  # budget used up
    assert client.calls == 2
    await checker.save()

    again = SafetyChecker(session, SETTINGS, client, lookups=5)
    await again.load()
    assert (await again.check({**base, "address": "Safe"})).status == "ok"
    assert (await again.check({**base, "address": "Trap"})).status == "blocked"
    assert client.calls == 2  # both answered from the cache
    assert "sol:Trap" in await sm.blocked_keys(session)


async def test_unsupported_chain_is_never_looked_up(session):
    client = FakeClient({})
    checker = SafetyChecker(session, SETTINGS, client)
    await checker.load()
    result = await checker.check({"chain": "elysium", "address": "0xabc", "liquidity_usd": 50_000})
    assert result.status == "unverified" and client.calls == 0


async def test_discovery_hides_scams_and_only_alerts_verified(session):
    client = FakeClient({"Safe": SAFE, "Trap": TRAP})
    pool_rows = [
        ("Safe", "SAFE"), ("Trap", "TRAP"),
    ]

    async def fake_collect(settings, c, public, smart_tokens):
        pool = {}
        for address, symbol in pool_rows:
            merge_candidate(pool, {"chain": "sol", "address": address, "symbol": symbol,
                                   "liquidity_usd": 60_000}, "gecko_trending", 1, 5)
            merge_candidate(pool, {"chain": "sol", "address": address}, "hot_search", 1, 5)
        # a token GMGN's trending row already vouches for, no lookup needed
        merge_candidate(pool, {"chain": "sol", "address": "Row", "symbol": "ROW", "is_honeypot": False,
                               "rug_ratio": 0.01, "liquidity_usd": 60_000}, "gmgn_trending_5m", 1, 5)
        return pool

    import app.services.discovery as discovery
    original = discovery.collect_candidates
    discovery.collect_candidates = fake_collect

    class Alerts:
        events = []

        async def create_provider_alert(self, s, payload, event_id=None):
            Alerts.events.append(payload["symbol"])
            return object()

    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol",
                        discovery_alert_score=1)
    try:
        summary = await refresh_discovery(session, settings, client, None, Alerts())
    finally:
        discovery.collect_candidates = original
    ranked, _ = await sm.load_snapshot(session, "hot_tokens")
    symbols = {r["symbol"] for r in ranked}
    assert symbols == {"SAFE", "ROW"} and summary["unsafe_hidden"] == 1
    assert "TRAP" not in Alerts.events and set(Alerts.events) <= {"SAFE", "ROW"}
    assert all(r["security_status"] == "ok" for r in ranked)


def test_gmgn_string_flags_are_parsed_not_truthy():
    from app.services.gmgn_market import _flag, _token_row

    assert _flag("no") is False and _flag("yes") is True and _flag("unknown") is None
    assert _flag(0) is False and _flag(1) is True and _flag(None) is None and _flag("") is None
    row = _token_row("robinhood", {"address": "0x1", "symbol": "X", "is_honeypot": "no", "is_wash_trading": "unknown"})
    assert row["is_honeypot"] is False and row["is_wash_trading"] is None
    # a trenches row that says 'yes' is still a honeypot
    assert _token_row("sol", {"address": "a", "symbol": "Y", "is_honeypot": "yes"})["is_honeypot"] is True
