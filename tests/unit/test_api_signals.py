"""/api/v1 signals, accuracy and backtest endpoints."""

from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import Signal, SmartMoneyTrade
from tests.unit.test_api_v1 import Env

NOW = datetime.now(UTC)


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def seed(env, objects):
    async def go(session):
        session.add_all(objects)
        await session.commit()

    env.run(go)


def sig(key, token, level="strong", status="partial", p1=None, entry=1.0, hours_ago=5, chain="sol"):
    return Signal(signal_key=key, chain=chain, token_address=token, token_symbol=token[:3], detected_at=NOW - timedelta(hours=hours_ago),
                  level=level, score=70, independent_buyers=3, entry_price=entry, price_1h=p1, status=status,
                  payload={"reasons": ["+30 voters"], "caveats": []})


def test_signal_list_filters_and_returns_net_of_cost(env):
    seed(env, [sig("a", "AAA", p1=1.5), sig("b", "BBB", level="moderate", status="nodata", entry=None, hours_ago=3),
               sig("c", "CCC", p1=0.5, hours_ago=1)])
    client = env.client()
    body = client.get("/api/v1/signals").json()
    assert body["meta"]["pagination"]["total"] == 3 and [s["token_address"] for s in body["data"]] == ["CCC", "BBB", "AAA"]
    a = next(s for s in body["data"] if s["token_address"] == "AAA")
    assert a["return_1h"] == 0.47 and a["return_6h"] is None and a["reasons"] == ["+30 voters"]
    assert next(s for s in client.get("/api/v1/signals?cost_pct=0").json()["data"] if s["token_address"] == "AAA")["return_1h"] == 0.5
    assert client.get("/api/v1/signals?level=moderate").json()["meta"]["pagination"]["total"] == 1
    assert client.get("/api/v1/signals?status=nodata").json()["data"][0]["token_address"] == "BBB"
    assert client.get("/api/v1/signals?token=aaa").json()["meta"]["pagination"]["total"] == 1
    assert client.get("/api/v1/signals?level=bogus").status_code == 422


def test_accuracy_endpoint(env):
    seed(env, [sig("a", "AAA", p1=1.5), sig("c", "CCC", p1=0.5), sig("n", "NNN", status="nodata", entry=None)])
    data = env.client().get("/api/v1/signals/accuracy?days=7").json()["data"]
    assert data["total"] == 3 and data["by_status"]["nodata"] == 1
    h = data["by_horizon"]["1h"]
    assert h["win_rate"] == 0.5 and h["win_rate_floor"] == round(1 / 3, 4) and data["notes"]


def test_backtest_endpoint_validates_and_reports(env):
    t0 = NOW - timedelta(days=2)
    rows = [SmartMoneyTrade(trade_key=f"b{i}", chain="sol", source="smartmoney", wallet=f"W{i}", side="buy", token_address="TOKB",
                            token_symbol="TKB", amount_usd=700, price_usd=1.0, is_open_or_close=0, traded_at=t0 + timedelta(minutes=i * 10))
            for i in range(4)]
    seed(env, rows)
    client = env.client()
    data = client.get("/api/v1/signals/backtest?days=7&min_independent=3").json()["data"]
    assert data["signals_found"] >= 1 and data["coverage"]["tokens_replayed"] == 1
    assert data["summary"]["by_horizon"]["24h"]["nodata"] >= 1   # nothing printed after the signals: reported, not hidden
    assert data["params"]["cost_pct"] == 3.0 and data["method"]
    assert client.get("/api/v1/signals/backtest?days=0").status_code == 422
    assert client.get("/api/v1/signals/backtest?min_level=huge").status_code == 422
    empty = client.get("/api/v1/signals/backtest?chain=bsc").json()["data"]
    assert empty["signals_found"] == 0 and empty["coverage"]["tokens_replayed"] == 0
