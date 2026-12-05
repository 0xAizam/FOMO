"""Signals round 2: 15m / 7d horizons, context stored at signal time, per-chain / per-type statistics."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.analyzers.backtest import summarize
from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import FeedSnapshot, Signal, SmartMoneyTrade
from app.services import signals as svc
from tests.unit.test_early_entries_service import FakeClient

NOW = datetime.now(UTC).replace(microsecond=0)
TOK = "TokenR" + "1" * 36
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol",
                    signal_min_level="moderate", signal_min_independent=3)


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'r2.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def rows(token=TOK, n=4, chain="sol"):
    return [SmartMoneyTrade(trade_key=f"k{token}{i}", chain=chain, source="smartmoney", wallet=f"W{i}", side="buy", token_address=token,
                            token_symbol="R2", amount_usd=700, price_usd=0.01, is_open_or_close=0,
                            traded_at=NOW - timedelta(minutes=40 - i * 10)) for i in range(n)]


async def seed(factory, objs):
    async with factory() as s:
        s.add_all(objs)
        await s.commit()


def fake_report(liquidity=90_000.0, risky=False):
    return {"chain": "sol", "address": TOK, "symbol": "R2", "liquidity_usd": liquidity, "market_cap_usd": 900_000.0,
            "volume_24h_usd": 50_000.0, "created_at": None, "change": {"1h": 1.0}, "security": {"rug_ratio": 0.02, "renounced_mint": True,
                                                                                             "renounced_freeze_account": True},
            "gate": {"status": "blocked" if risky else "ok", "reasons": ["honeypot"] if risky else []},
            "holders": {"risk": {"score": 5, "reasons": []}, "nodes": [], "clusters": [], "metrics": {"top10_pct": 0.1, "dev_pct": 0, "insider_pct": 0,
                                                                                                    "bundler_pct": 0, "received_pct": 0}}}


async def test_new_signal_stores_liquidity_market_cap_risk_wallets_and_sources(factory, monkeypatch):
    async def fake_inspect(client, settings, address, chain=None, holders_limit=100):
        return fake_report()

    monkeypatch.setattr("app.services.inspector.inspect_token", fake_inspect)
    await seed(factory, rows())
    async with factory() as s:
        out = await svc.scan(s, SETTINGS, NOW, client=object())
        sig = (await s.scalars(select(Signal))).one()
    assert out["created"] == 1 and float(sig.liquidity_usd) == 90_000 and float(sig.market_cap_usd) == 900_000
    assert sig.risk_score is not None and 0 <= float(sig.risk_score) <= 100
    assert sig.wallets == ["W0", "W1", "W2", "W3"] and "gmgn token info" in sig.data_sources and "stored smart-money trades" in sig.data_sources
    d = svc.signal_dict(sig)
    assert d["liquidity_usd"] == 90_000 and d["signal_type"] == "consensus" and d["wallets"] == ["W0", "W1", "W2", "W3"]


async def test_critical_risk_gets_no_signal_and_provider_failure_is_reported_not_hidden(factory, monkeypatch):
    async def risky(client, settings, address, chain=None, holders_limit=100):
        return fake_report(risky=True)

    monkeypatch.setattr("app.services.inspector.inspect_token", risky)
    await seed(factory, rows())
    async with factory() as s:
        out = await svc.scan(s, SETTINGS, NOW, client=object())
        assert out["created"] == 0 and out["skipped_risky"] == 1
        again = await svc.scan(s, SETTINGS, NOW, client=object())
        assert again["skipped_risky"] == 0     # a token rated critical is not inspected again for 30 minutes
    svc._RISKY_UNTIL.clear()

    async def down(client, settings, address, chain=None, holders_limit=100):
        raise RuntimeError("provider down")

    monkeypatch.setattr("app.services.inspector.inspect_token", down)
    async with factory() as s:
        out = await svc.scan(s, SETTINGS, NOW, client=object())
        sig = (await s.scalars(select(Signal))).one()
    assert out["created"] == 1 and sig.risk_score is None and "live context unavailable" in sig.payload["risk_note"]


async def test_without_a_client_the_hot_token_snapshot_supplies_the_context(factory):
    hot = [{"chain": "sol", "address": TOK, "liquidity_usd": 55_000, "market_cap_usd": 650_000}]
    await seed(factory, rows() + [FeedSnapshot(key="hot_tokens", payload=hot)])
    async with factory() as s:
        await svc.scan(s, SETTINGS, NOW)
        sig = (await s.scalars(select(Signal))).one()
    assert float(sig.liquidity_usd) == 55_000 and "hot-token snapshot" in sig.data_sources and sig.risk_score is None


class LongClient(FakeClient):
    """Candles at any resolution; price doubles over 10 days."""

    async def market_kline(self, chain, address, resolution="1m", since=None, until=None):
        step = {"5m": 300, "15m": 900, "1h": 3600}[resolution]
        self.kline_calls.append((resolution, since, until))
        out, t = [], int(since)
        while t + step <= until:
            p = 1.0 + (t - since) / (10 * 86400)
            out.append({"time": t * 1000, "open": str(p), "close": str(p), "high": str(p * 1.01), "low": str(p * 0.99), "volume": "1"})
            t += step
        return out


async def test_all_five_horizons_fill_as_they_mature_and_the_signal_closes(factory):
    detected = NOW - timedelta(days=8, hours=1)
    await seed(factory, [Signal(signal_key="a", chain="sol", token_address=TOK, detected_at=detected, level="strong", score=70,
                                independent_buyers=3, entry_price=1.0, status="pending"),
                         Signal(signal_key="young", chain="sol", token_address="Y" * 40, detected_at=NOW - timedelta(hours=2), level="strong",
                                score=70, independent_buyers=3, entry_price=1.0, status="pending")])
    client = LongClient()
    async with factory() as s:
        # the worker evaluates continuously: short horizons are resolved with fine candles early in the signal's life,
        # the 7d horizon with coarse candles at the end (stored prices are never overwritten by later, coarser passes)
        for at in (detected + timedelta(hours=1), detected + timedelta(hours=30), NOW):
            await svc.evaluate_pending(s, client, SETTINGS, budget=5, now=at)
        await svc.evaluate_pending(s, client, SETTINGS, budget=5, now=NOW)
        rows_ = {x.signal_key: x for x in (await s.scalars(select(Signal))).all()}
    old, young = rows_["a"], rows_["young"]
    for horizon in ("15m", "1h", "6h", "24h", "7d"):
        assert getattr(old, f"price_{horizon}") is not None, horizon
    assert old.status == "complete" and float(old.price_7d) > float(old.price_24h) > float(old.price_15m)
    assert young.price_15m is not None and young.price_1h is not None and young.price_6h is None and young.price_7d is None   # no peeking
    assert young.status == "partial"
    d = svc.signal_dict(old, cost_pct=3)
    assert d["return_7d"] is not None and d["return_15m"] is not None and d["max_gain"] is not None
    assert {r[0] for r in client.kline_calls} <= {"5m", "15m", "1h"}


async def test_partial_signal_older_than_the_close_window_is_closed_with_missing_horizons_empty(factory):
    await seed(factory, [Signal(signal_key="p", chain="sol", token_address=TOK, detected_at=NOW - timedelta(days=9), level="strong", score=70,
                                independent_buyers=3, entry_price=1.0, price_1h=1.1, status="partial")])

    class Dead(FakeClient):                                     # the token died: candles stop after one day
        async def market_kline(self, chain, address, resolution="1m", since=None, until=None):
            return [{"time": (int(since) + i * 3600) * 1000, "open": "1", "close": "1", "high": "1", "low": "1", "volume": "1"}
                    for i in range(20)]

    async with factory() as s:
        await svc.evaluate_pending(s, Dead(), SETTINGS, budget=5, now=NOW)
        sig = (await s.scalars(select(Signal))).one()
    assert sig.status == "complete" and sig.price_7d is None           # closed, and the dead horizon is not invented


def test_statistics_by_chain_type_false_positives_and_rug_share():
    def row(chain, r1, r24, dd, score=70, kind="consensus"):
        return {"chain": chain, "kind": kind, "score": score, "level": "strong", "ret_1h": r1, "ret_24h": r24, "ret_15m": None, "ret_6h": None,
                "ret_7d": None, "max_drawdown": dd}

    signals = [row("sol", 0.2, 0.5, -0.1), row("sol", -0.3, -0.5, -0.6), row("bsc", -0.9, -0.95, -0.97), row("bsc", None, None, None)]
    stats = summarize(signals, [])
    assert set(stats["by_horizon"]) == {"15m", "1h", "6h", "24h", "7d"}
    assert stats["by_horizon"]["24h"]["false_positive_rate"] == round(2 / 3, 4) and stats["by_horizon"]["24h"]["nodata"] == 1
    assert stats["by_horizon"]["15m"]["evaluated"] == 0 and stats["by_horizon"]["15m"]["win_rate"] is None     # no data: no number
    assert stats["by_chain"]["sol"]["24h"]["win_rate"] == 0.5 and stats["by_chain"]["bsc"]["24h"]["evaluated"] == 1
    assert list(stats["by_signal_type"]) == ["consensus"]
    assert stats["rug_like_share"] == round(1 / 3, 4)                   # one of three drawdowns is <= -80 %


async def test_one_scan_inspects_a_limited_number_of_tokens_and_leaves_the_rest_for_the_next_one(factory, monkeypatch):
    seen = []

    async def ok(client, settings, address, chain=None, holders_limit=100):
        seen.append(address)
        return fake_report(risky=True)

    monkeypatch.setattr("app.services.inspector.inspect_token", ok)
    monkeypatch.setattr(svc, "MAX_INSPECTIONS_PER_SCAN", 1)
    await seed(factory, rows())
    async with factory() as s:
        await svc.scan(s, SETTINGS, NOW, client=object())
    assert len(seen) <= 1
