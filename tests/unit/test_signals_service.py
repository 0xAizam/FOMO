from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import FeedSnapshot, Signal, SmartMoneyTrade
from app.services import signals as svc
from app.services.smart_money import SECURITY_KEY
from tests.unit.test_early_entries_service import FakeClient, rising

NOW = datetime.now(UTC).replace(microsecond=0)
TOK = "TokenS" + "1" * 36
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol",
                    signal_min_level="moderate", signal_min_independent=3, signal_cooldown_hours=6)


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'sig.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def row(i, wallet, minutes_ago, price=0.01, token=TOK, side="buy", usd=700.0):
    return SmartMoneyTrade(trade_key=f"k{token}{i}{wallet}{side}", chain="sol", source="smartmoney", wallet=wallet, side=side,
                           token_address=token, token_symbol="SIG", amount_usd=usd, price_usd=price, is_open_or_close=0,
                           traded_at=NOW - timedelta(minutes=minutes_ago))


async def seed(factory, rows):
    async with factory() as s:
        s.add_all(rows)
        await s.commit()


async def test_scan_stores_one_signal_per_cooldown_with_a_fresh_entry_price(factory):
    await seed(factory, [row(i, f"W{i}", 40 - i * 10) for i in range(4)])
    async with factory() as s:
        assert (await svc.scan(s, SETTINGS, NOW))["created"] == 1
        assert (await svc.scan(s, SETTINGS, NOW + timedelta(minutes=1)))["created"] == 0   # cooldown
        signal = (await s.scalars(select(Signal))).one()
        assert signal.status == "pending" and float(signal.entry_price) == 0.01 and signal.independent_buyers == 4
        assert signal.payload["reasons"] and signal.payload["entry_price_source"]


async def test_scan_ignores_weak_consensus_blocked_tokens_and_stale_prices(factory):
    other = "TokenB" + "2" * 36
    stale = "TokenC" + "3" * 36
    rows = [row(i, f"W{i}", 40 - i * 10) for i in range(2)]                       # only 2 buyers
    rows += [row(i, f"B{i}", 40 - i * 10, token=other) for i in range(4)]        # blocked by the safety cache
    rows += [row(i, f"C{i}", 600 - i * 10, token=stale) for i in range(4)]       # newest price is 9h+ old
    rows.append(FeedSnapshot(key=SECURITY_KEY, payload={f"sol:{other}": {"status": "blocked", "reasons": ["honeypot"], "ts": NOW.timestamp()}}))
    await seed(factory, rows)
    async with factory() as s:
        result = await svc.scan(s, SETTINGS, NOW)
        got = {x.token_address: x for x in (await s.scalars(select(Signal))).all()}
        assert other not in got and TOK not in got
        assert stale in got and got[stale].status == "nodata" and got[stale].entry_price is None   # no price = no claim
        assert result["created"] == 1


async def test_disabled_scan_creates_nothing(factory):
    await seed(factory, [row(i, f"W{i}", 40 - i * 10) for i in range(4)])
    async with factory() as s:
        off = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", signals_enabled=False)
        assert (await svc.scan(s, off, NOW))["created"] == 0


async def test_evaluation_fills_horizons_without_peeking_and_gives_up_without_data(factory):
    detected = NOW - timedelta(hours=2)
    async with factory() as s:
        s.add(Signal(signal_key="a", chain="sol", token_address=TOK, detected_at=detected, level="strong", score=70,
                     independent_buyers=3, entry_price=1.0, status="pending"))
        s.add(Signal(signal_key="old", chain="sol", token_address="OLD" * 12, detected_at=NOW - timedelta(days=4), level="strong",
                     score=70, independent_buyers=3, entry_price=1.0, status="pending"))
        s.add(Signal(signal_key="np", chain="sol", token_address="NP" * 20, detected_at=detected, level="strong", score=70,
                     independent_buyers=3, entry_price=None, status="nodata"))
        await s.commit()
    client = FakeClient(candles=rising(1.0, 1.6))
    async with factory() as s:
        out = await svc.evaluate_pending(s, client, SETTINGS, budget=5, now=NOW)
        rows = {x.signal_key: x for x in (await s.scalars(select(Signal))).all()}
        assert out["requests"] == 1 and rows["a"].price_1h is not None and rows["a"].price_6h is None
        assert rows["a"].status == "partial" and float(rows["a"].max_price_after) > 1.0
        assert rows["old"].status == "nodata" and rows["np"].status == "nodata"
        d = svc.signal_dict(rows["a"], cost_pct=3)
        assert d["return_1h"] is not None and d["return_6h"] is None and d["net_of_cost_pct"] == 3


async def test_evaluation_stops_on_rate_limit_and_keeps_the_signal_pending(factory):
    async with factory() as s:
        s.add(Signal(signal_key="a", chain="sol", token_address=TOK, detected_at=NOW - timedelta(hours=2), level="strong",
                     score=70, independent_buyers=3, entry_price=1.0, status="pending"))
        await s.commit()
    async with factory() as s:
        await svc.evaluate_pending(s, FakeClient(rate_limited=True, candles=rising(1, 2)), SETTINGS, 5, NOW)
        assert (await s.scalars(select(Signal))).one().status == "pending"


async def test_accuracy_reports_nodata_and_net_returns(factory):
    async with factory() as s:
        s.add_all([
            Signal(signal_key="w", chain="sol", token_address="A", detected_at=NOW - timedelta(days=1), level="strong", score=70,
                   independent_buyers=3, entry_price=1.0, price_1h=1.5, status="partial"),
            Signal(signal_key="l", chain="sol", token_address="B", detected_at=NOW - timedelta(days=1), level="moderate", score=45,
                   independent_buyers=3, entry_price=1.0, price_1h=0.5, status="partial"),
            Signal(signal_key="n", chain="sol", token_address="C", detected_at=NOW - timedelta(days=1), level="moderate", score=45,
                   independent_buyers=3, entry_price=None, status="nodata"),
        ])
        await s.commit()
        data = await svc.accuracy(s, NOW - timedelta(days=30), cost_pct=3)
        h = data["by_horizon"]["1h"]
        assert data["total"] == 3 and h["evaluated"] == 2 and h["win_rate"] == 0.5 and h["nodata"] == 1
        assert h["win_rate_floor"] == round(1 / 3, 4) and round(h["best"], 2) == 0.47


async def test_backtest_replays_history_and_reports_coverage(factory):
    t0 = NOW - timedelta(days=2)
    rows = []
    for i in range(4):
        rows.append(SmartMoneyTrade(trade_key=f"b{i}", chain="sol", source="smartmoney", wallet=f"W{i}", side="buy", token_address=TOK,
                                    token_symbol="SIG", amount_usd=700, price_usd=1.0, is_open_or_close=0,
                                    traded_at=t0 + timedelta(minutes=i * 10)))
    # later observed prices (another wallet selling) give the outcome
    for j, (h, p) in enumerate(((1.0, 1.4), (2.0, 1.8), (25.0, 2.5))):
        rows.append(SmartMoneyTrade(trade_key=f"p{j}", chain="sol", source="smartmoney", wallet="Z", side="sell", token_address=TOK,
                                    token_symbol="SIG", amount_usd=100, price_usd=p, is_open_or_close=0,
                                    traded_at=t0 + timedelta(minutes=30, hours=h)))
    await seed(factory, rows)
    async with factory() as s:
        data = await svc.run_backtest(s, now=NOW, days=7, entry_delay_minutes=5)
    assert data["signals_found"] >= 1 and data["coverage"]["tokens_replayed"] == 1 and data["coverage"]["history_days"] >= 1.9
    h1 = data["summary"]["by_horizon"]["1h"]
    assert h1["evaluated"] >= 1
    assert any("Clusters are not used" in m for m in data["method"]) and data["limitations"]
    assert data["signals"][0]["token"] == f"sol:{TOK}"


async def test_an_old_trade_price_is_replaced_by_the_price_at_detection(factory, monkeypatch):
    from app.services import inspector
    from app.services.alert_service import AlertService

    stale = "TokenD" + "4" * 36
    await seed(factory, [row(i, f"D{i}", 600 - i * 10, token=stale) for i in range(4)])          # newest trade 9h+ old

    async def offline(*a, **k):
        raise RuntimeError("GMGN down")

    async def public(chain, address):
        return {"price_usd": 0.0234}
    monkeypatch.setattr(inspector, "inspect_token", offline)
    monkeypatch.setattr(AlertService, "_live_market", staticmethod(public))
    async with factory() as s:
        await svc.scan(s, SETTINGS, NOW, client=object())
        sig = (await s.scalars(select(Signal).where(Signal.token_address == stale))).one()
        assert sig.status == "pending" and float(sig.entry_price) == 0.0234 and sig.entry_price_at.replace(tzinfo=UTC) == NOW
        assert "DexScreener" in sig.payload["entry_price_source"]
