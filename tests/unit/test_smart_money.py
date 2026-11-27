from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Base
from app.providers.gmgn import GmgnClient
from app.services import smart_money as sm

NOW = datetime.now(UTC)
MINT = "8Cvy12PCoCH9z7cnoTVcuWxDm8NCapwY9UP2hEb1pump"


def raw(wallet="w1", side="buy", base=MINT, symbol="1sol", usd=200, minutes_ago=5, tags=None,
        is_open=0, tx=None):
    return {
        "transaction_hash": tx or f"{wallet}-{side}-{base}-{minutes_ago}",
        "maker": wallet, "side": side, "base_address": base, "amount_usd": usd,
        "price_usd": 0.001, "buy_cost_usd": 0, "is_open_or_close": is_open,
        "timestamp": int((NOW - timedelta(minutes=minutes_ago)).timestamp()),
        "base_token": {"symbol": symbol, "launchpad": "pump"},
        "maker_info": {"name": "", "tags": tags or ["smart_degen"]},
    }


def trade(**kwargs):
    kind = kwargs.pop("kind", "smartmoney")
    return sm.normalize_trade("sol", kind, raw(**kwargs))


def test_normalize_skips_quote_leg_and_bad_rows():
    assert trade(base="So11111111111111111111111111111111111111112", symbol="SOL") is None
    assert trade(base="0x4200000000000000000000000000000000000006", symbol="WETH") is None
    assert trade(symbol="USDC") is None
    assert sm.normalize_trade("sol", "smartmoney", {"side": "buy"}) is None
    assert sm.normalize_trade("sol", "smartmoney", raw(side="transfer")) is None
    good = trade()
    assert good["token_symbol"] == "1sol" and good["launchpad"] == "pump"
    assert good["traded_at"].tzinfo is not None


def test_cluster_of_smart_wallets_is_strong():
    trades = [trade(wallet=f"w{i}", minutes_ago=i) for i in range(4)]
    (row,) = sm.aggregate_tokens(trades, now=NOW, cluster_min=3)
    assert row["level"] == "strong"
    assert row["smart_buyers"] == 4 and row["buy_usd"] == 800
    assert row["net_usd"] == 800


def test_kol_joining_a_cluster_is_very_strong():
    trades = [trade(wallet=f"w{i}") for i in range(3)]
    trades.append(trade(wallet="kol1", kind="kol", tags=["kol"]))
    (row,) = sm.aggregate_tokens(trades, now=NOW, cluster_min=3)
    assert row["level"] == "very_strong" and row["kol_buyers"] == 1


def test_kol_only_is_weak_and_flagged():
    (row,) = sm.aggregate_tokens([trade(wallet="k", kind="kol", tags=["kol"])], now=NOW)
    assert row["level"] == "weak"
    assert "KOL only, no smart wallets" in row["flags"]


def test_smart_money_exit_lowers_score_and_flags():
    buys = [trade(wallet=f"w{i}") for i in range(3)]
    exits = [trade(wallet=f"w{i}", side="sell", is_open=1, usd=500) for i in range(3)]
    (clean,) = sm.aggregate_tokens(buys, now=NOW)
    (exiting,) = sm.aggregate_tokens(buys + exits, now=NOW)
    assert "smart money exiting" in exiting["flags"]
    assert exiting["score"] < clean["score"]


def test_min_trade_filters_dust_and_sorting_puts_strong_first():
    dust = [trade(wallet="d", base="dust", symbol="DUST", usd=5)]
    strong = [trade(wallet=f"w{i}") for i in range(3)]
    rows = sm.aggregate_tokens(dust + strong, now=NOW, min_trade_usd=50)
    assert [r["symbol"] for r in rows] == ["1sol"]


def test_wallet_aggregation():
    rows = sm.aggregate_wallets([trade(wallet="a"), trade(wallet="a", base="x1", symbol="X"), trade(wallet="b")])
    assert rows[0]["wallet"] == "a" and rows[0]["tokens"] == 2 and rows[0]["buys"] == 2


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def test_ingest_deduplicates(session):
    batch = [trade(wallet="a"), trade(wallet="a"), trade(wallet="b")]
    assert await sm.ingest_trades(session, batch) == 2
    assert await sm.ingest_trades(session, batch) == 0
    stored = await sm.recent_trades(session, 60)
    assert len(stored) == 2


class FakeClient(GmgnClient):
    def __init__(self):
        super().__init__(auto_install=False)

    async def token_security(self, chain, address):  # never hit the real CLI in tests
        return {"honeypot": 0, "is_honeypot": None, "buy_tax": "0", "sell_tax": "0",
                "renounced_mint": True, "renounced_freeze_account": True, "top_10_holder_rate": "0.1"}

    async def track_trades(self, kind, chain="sol", limit=100, side=None):
        if kind == "kol":
            return [raw(wallet="kol1", tags=["kol"])]
        return [raw(wallet=f"w{i}") for i in range(3)] + [
            raw(base="So11111111111111111111111111111111111111112", symbol="SOL")
        ]


class CollectingAlerts:
    def __init__(self):
        self.events = []

    async def create_provider_alert(self, session, payload, event_id=None):
        self.events.append((payload, event_id))
        return object()


async def test_refresh_persists_snapshot_and_alerts_on_cluster(session):
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol")
    alerts = CollectingAlerts()
    summary = await sm.refresh_smart_money(session, settings, FakeClient(), alerts)
    assert summary["new_trades"] == 4 and summary["errors"] == 0
    snapshot, updated = await sm.load_snapshot(session, "smart_money_tokens")
    assert updated is not None and snapshot[0]["level"] == "very_strong"
    assert len(alerts.events) == 1
    payload, event_id = alerts.events[0]
    assert payload["type"] == "GMGN_SMART_MONEY" and event_id.endswith(":very_strong")
    # a second cycle with identical data adds nothing and the event id is stable
    again = await sm.refresh_smart_money(session, settings, FakeClient(), alerts)
    assert again["new_trades"] == 0
    assert alerts.events[1][1] == event_id
