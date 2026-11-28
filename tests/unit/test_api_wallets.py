"""/api/v1 wallet intelligence, early entries and timeline endpoints."""

from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import (
    EarlyEntry,
    Wallet,
    WalletPerformance,
    WalletPosition,
    WalletSnapshot,
    WalletTrade,
)
from tests.unit.test_api_v1 import Env, make_settings, seed_trades, trade

NOW = datetime.now(UTC)
W1 = "WalletOne" + "1" * 31
W2 = "WalletTwo" + "2" * 31
EVM = "0x" + "ab" * 20


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def wtrade(key, side, qty, usd, hours_ago, token="TokA", wallet=W1, chain="sol", fee=0.0):
    return WalletTrade(trade_key=key, chain=chain, wallet=wallet, token_address=token, token_symbol=token, side=side,
                       token_amount=qty, price_usd=usd / qty, usd_value=usd, fee_usd=fee,
                       traded_at=NOW - timedelta(hours=hours_ago))


def seed(env, objects):
    async def go(session):
        session.add_all(objects)
        await session.commit()

    env.run(go)


def snapshot(wallet, period, realized, total, hours_ago=0, chain="sol", cost=1000):
    return WalletSnapshot(chain=chain, wallet=wallet, captured_at=NOW - timedelta(hours=hours_ago), period=period,
                          source="gmgn_profits", realized_profit_usd=realized, realized_cost_usd=cost,
                          unrealized_profit_usd=total - realized, total_profit_usd=total, total_cost_usd=cost, buys=10, sells=9)


def six_profitable_round_trips(wallet=W1):
    rows = []
    for i in range(6):
        rows += [wtrade(f"b{i}", "buy", 10, 10, 100 - i, f"T{i}", wallet), wtrade(f"s{i}", "sell", 10, 15, 90 - i, f"T{i}", wallet)]
    return rows


def test_wallet_list_filters_sorts_and_paginates(env):
    seed(env, [
        Wallet(chain="sol", address=W1, name="Whale One", tracked=True, source="smartmoney", last_trade_at=NOW),
        Wallet(chain="sol", address=W2, source="smartmoney", last_trade_at=NOW - timedelta(days=1)),
        Wallet(chain="robinhood", address=EVM, source="kol"),
        snapshot(W1, "all", 800, 900), snapshot(W1, "all", 500, 600, hours_ago=10),   # an older snapshot must not win
        snapshot(W1, "30d", 100, 120), snapshot(W2, "all", -50, -40), snapshot(W2, "30d", -5, -5),
    ])
    client = env.client()
    data = client.get("/api/v1/wallets").json()
    assert [w["address"] for w in data["data"]] == [W1, W2, EVM]            # profit desc, wallets without data last
    first = data["data"][0]
    assert first["provider"]["all"]["total_profit_usd"] == 900 and first["provider"]["all"]["roi"] == 0.8
    assert first["tracked"] is True and first["name"] == "Whale One" and data["meta"]["pagination"]["total"] == 3
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"sort": "total_profit", "order": "asc"}).json()["data"]][:2] == [W2, W1]
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"tracked": "true"}).json()["data"]] == [W1]
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"chain": "robinhood"}).json()["data"]] == [EVM]
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"q": "whale"}).json()["data"]] == [W1]
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"min_total_profit_usd": 0}).json()["data"]] == [W1]
    assert [w["address"] for w in client.get("/api/v1/wallets", params={"limit": 1, "offset": 1}).json()["data"]] == [W2]
    assert client.get("/api/v1/wallets", params={"sort": "volume"}).status_code == 422


def test_tracking_a_wallet(env):
    client = env.client()
    created = client.post("/api/v1/wallets/tracked", params={"address": W2, "chain": "sol"})
    assert created.status_code == 201 and created.json()["data"]["tracked"] is True and "worker" in created.json()["meta"]["note"]
    listed = client.get("/api/v1/wallets", params={"tracked": "true"}).json()["data"]
    assert [w["address"] for w in listed] == [W2] and listed[0]["source"] == "tracked"
    assert client.post("/api/v1/wallets/tracked", params={"address": W2, "chain": "elysium"}).json()["error"]["code"] == "unsupported_chain"
    assert client.delete(f"/api/v1/wallets/tracked/sol/{W2}").json()["data"] == {"tracked": False}
    assert client.delete("/api/v1/wallets/tracked/sol/Unknown" + "x" * 30).json()["error"]["code"] == "not_found"


def test_profile_combines_provider_numbers_computed_performance_and_honest_warnings(env):
    seed(env, [Wallet(chain="sol", address=W1, tracked=True, source="smartmoney", history_complete=True,
                      history_oldest_ts=int((NOW - timedelta(days=5)).timestamp())),
               snapshot(W1, "all", 800, 900), *six_profitable_round_trips(),
               wtrade("open", "buy", 100, 50, 3, "TokOpen"),
               WalletPosition(chain="sol", wallet=W1, token_address="TokOpen", token_symbol="OP", balance=100, usd_value=80,
                              realized_profit_usd=0, unrealized_profit_usd=30, total_profit_usd=30)])
    data = env.client().get(f"/api/v1/wallets/{W1}").json()["data"]
    assert data["wallet"]["address"] == W1 and data["provider"]["all"]["gmgn_profits"]["total_profit_usd"] == 900
    allw = data["computed"]["windows"]["all"]
    assert allw["realized_pnl_usd"] == 6 * 5 and allw["trades_won"] == 6 and allw["win_rate"] == 1.0
    assert allw["reliability"] == "complete" and allw["assessment"] == "profitable"
    assert data["computed"]["unrealized"]["pnl_usd"] == 30 and data["computed"]["unrealized"]["complete"] is True  # 100 tokens priced at 0.8
    assert data["positions"][0]["symbol"] == "OP" and data["early_entries"]["entries_total"] == 0
    assert any("volume" in text for text in data["limitations"])
    assert set(data["computed"]["windows"]) == {"24h", "7d", "30d", "90d", "all"}


def test_performance_window_curve_and_insufficient_data(env):
    seed(env, [Wallet(chain="sol", address=W1, source="smartmoney"), Wallet(chain="sol", address=W2, source="smartmoney"),
               *six_profitable_round_trips(W1), wtrade("x1", "buy", 1, 1_000_000, 5, wallet=W2), wtrade("x2", "sell", 1, 2_000_000, 4, wallet=W2)])
    client = env.client()
    big = client.get(f"/api/v1/wallets/{W1}/performance", params={"window": "all"}).json()["data"]
    assert big["metrics"]["realized_pnl_usd"] == 30 and len(big["curve"]) == 6 and big["tokens"][0]["avg_exit_price"] == 1.5
    assert big["metrics"]["reliability"] == "partial" and any("first trade" in w for w in big["metrics"]["warnings"])
    day = client.get(f"/api/v1/wallets/{W1}/performance", params={"window": "24h"}).json()["data"]
    assert day["metrics"]["realized_pnl_usd"] == 0 and "curve" not in day
    volume_only = client.get(f"/api/v1/wallets/{W2}/performance").json()["data"]["metrics"]
    assert volume_only["realized_pnl_usd"] == 1_000_000 and volume_only["assessment"] == "insufficient_data"  # huge volume, no verdict
    assert client.get(f"/api/v1/wallets/{W1}/performance", params={"window": "1y"}).status_code == 422


def test_unknown_and_ambiguous_wallets(env):
    seed(env, [Wallet(chain="bsc", address=EVM, source="smartmoney"), Wallet(chain="base", address=EVM, source="smartmoney")])
    client = env.client()
    assert client.get("/api/v1/wallets/NotKnown" + "x" * 30).json()["error"]["code"] == "not_found"
    ambiguous = client.get(f"/api/v1/wallets/{EVM}")
    assert ambiguous.status_code == 422 and ambiguous.json()["error"]["code"] == "ambiguous_chain"
    assert client.get(f"/api/v1/wallets/{EVM}", params={"chain": "base"}).status_code == 200
    assert client.get(f"/api/v1/wallets/{EVM.upper().replace('0X', '0x')}", params={"chain": "bsc"}).status_code == 200


def test_trades_endpoint_is_filterable_and_paginated(env):
    seed(env, [Wallet(chain="sol", address=W1, source="smartmoney", history_complete=False), *six_profitable_round_trips()])
    client = env.client()
    page = client.get(f"/api/v1/wallets/{W1}/trades", params={"limit": 5}).json()
    assert page["meta"]["pagination"]["total"] == 12 and len(page["data"]) == 5 and page["meta"]["coverage"]["history_complete"] is False
    assert page["data"][0]["traded_at"] >= page["data"][-1]["traded_at"]                        # newest first
    assert client.get(f"/api/v1/wallets/{W1}/trades", params={"side": "sell"}).json()["meta"]["pagination"]["total"] == 6
    assert client.get(f"/api/v1/wallets/{W1}/trades", params={"token": "t3"}).json()["meta"]["pagination"]["total"] == 2
    since = (NOW - timedelta(hours=92)).isoformat().replace("+00:00", "Z")
    assert client.get(f"/api/v1/wallets/{W1}/trades", params={"since": since}).json()["meta"]["pagination"]["total"] == 6  # only the sells (85-90h ago) are newer than 92h
    assert client.get(f"/api/v1/wallets/{W1}/trades", params={"side": "swap"}).status_code == 422


def test_history_provider_and_computed(env):
    seed(env, [Wallet(chain="sol", address=W1, source="smartmoney"),
               snapshot(W1, "all", 100, 110, hours_ago=6), snapshot(W1, "all", 120, 130, hours_ago=3), snapshot(W1, "all", 140, 150),
               WalletPerformance(chain="sol", wallet=W1, window="all", computed_on="2026-11-27", computed_at=NOW - timedelta(days=1),
                                 reliability="partial", metrics={"realized_pnl_usd": 10}, coverage={}),
               WalletPerformance(chain="sol", wallet=W1, window="all", computed_on="2026-11-28", computed_at=NOW,
                                 reliability="partial", metrics={"realized_pnl_usd": 20}, coverage={})])
    client = env.client()
    series = client.get(f"/api/v1/wallets/{W1}/history", params={"period": "all", "limit": 2}).json()
    assert [s["total_profit_usd"] for s in series["data"]] == [150, 130] and series["meta"]["pagination"]["total"] == 3
    computed = client.get(f"/api/v1/wallets/{W1}/history", params={"kind": "computed", "period": "all"}).json()
    assert [c["metrics"]["realized_pnl_usd"] for c in computed["data"]] == [20, 10]
    assert client.get(f"/api/v1/wallets/{W1}/history", params={"period": "24h"}).json()["error"]["code"] == "validation_error"
    assert client.get(f"/api/v1/wallets/{W1}/history", params={"kind": "computed", "period": "1d"}).status_code == 422


def entry(i, wallet=W1, score=80, kind="entry", status="complete", token=None, chain="sol"):
    return EarlyEntry(kind=kind, chain=chain, wallet=wallet, token_address=token or f"Tok{i}", token_symbol=f"T{i}",
                      token_created_at=NOW - timedelta(days=3, minutes=5), event_at=NOW - timedelta(days=2, hours=i),
                      delay_seconds=300, price_usd=1.0, usd_size=100, price_24h=2.0, max_price_after=2.5, min_price_after=0.9,
                      status=status, score=score)


def test_early_entries_listing_and_wallet_summary(env):
    seed(env, [Wallet(chain="sol", address=W1, source="smartmoney"), entry(1, score=90), entry(2, score=70), entry(3, score=85),
               entry(4, score=None, status="pending"), entry(5, wallet=W2, score=60),
               entry(9, kind="exit", status="complete", score=100)])
    client = env.client()
    allp = client.get("/api/v1/early-entries").json()
    assert allp["meta"]["pagination"]["total"] == 5 and "matured" in allp["meta"]["note"]
    top = client.get("/api/v1/early-entries", params={"min_score": 80}).json()["data"]
    assert {e["token_symbol"] for e in top} == {"T1", "T3"} and top[0]["return_24h"] == 1.0 and top[0]["max_drawdown_after"] == pytest.approx(-0.1)
    assert client.get("/api/v1/early-entries", params={"status": "pending"}).json()["meta"]["pagination"]["total"] == 1
    assert client.get("/api/v1/early-entries", params={"wallet": W2.upper()}).json()["meta"]["pagination"]["total"] == 1
    exits = client.get("/api/v1/early-entries", params={"kind": "exit"}).json()["data"]
    assert exits[0]["label"] == "exited_early_missed_gain"  # price rose 150% after the sale
    mine = client.get(f"/api/v1/wallets/{W1}/early-entries").json()
    summary = mine["meta"]["summary"]
    assert summary["entries_scored"] == 3 and 50 < summary["score"] < 90 and summary["entries_pending"] == 1
    assert summary["exits_total"] == 1 and mine["meta"]["pagination"]["total"] == 5
    assert client.get("/api/v1/early-entries", params={"kind": "swap"}).status_code == 422


def test_smart_money_timeline_endpoint(env):
    seed_trades(env, [trade("TokTL1", "w1", usd=100, minutes_ago=10), trade("TokTL1", "w2", usd=300, minutes_ago=20),
                      trade("TokTL1", "w1", side="sell", usd=50, minutes_ago=5), trade("TokTL1", "w3", usd=70, minutes_ago=60 * 24 * 5)])
    client = env.client()
    body = client.get("/api/v1/tokens/TokTL1/smart-money-timeline", params={"window": "1h"}).json()
    data = body["data"]
    assert data["summary"]["unique_buyers"] == 2 and data["summary"]["net_inflow_usd"] == 350 and len(data["buckets"]) == 12
    assert data["chain"] == "sol" and data["new_entrants"] == ["w1", "w2"] and "history_starts_at" in body["meta"]["note"]
    wide = client.get("/api/v1/tokens/toktl1/smart-money-timeline", params={"window": "7d"}).json()["data"]
    assert wide["summary"]["unique_buyers"] == 3 and wide["summary"]["new_entrants"] == 3
    assert client.get("/api/v1/tokens/NoSuchToken" + "x" * 20 + "/smart-money-timeline").json()["error"]["code"] == "not_found"
    assert client.get("/api/v1/tokens/TokTL1/smart-money-timeline", params={"window": "2d"}).status_code == 422


def test_timeline_needs_a_chain_when_the_address_exists_on_several(env):
    token = "0x" + "cd" * 20
    seed_trades(env, [trade(token, "w1", chain="bsc", key="b1"), trade(token, "w2", chain="base", key="b2")])
    client = env.client()
    ambiguous = client.get(f"/api/v1/tokens/{token}/smart-money-timeline")
    assert ambiguous.status_code == 422 and ambiguous.json()["error"]["code"] == "ambiguous_chain"
    assert client.get(f"/api/v1/tokens/{token}/smart-money-timeline", params={"chain": "base"}).status_code == 200


def test_wallet_endpoints_require_the_same_access_control(env):
    env.use(make_settings(api_auth_keys="secret-key"))
    remote = env.client(client=("10.0.0.7", 1000))
    assert remote.get("/api/v1/wallets").json()["error"]["code"] == "unauthorized"
    assert remote.get("/api/v1/wallets", headers={"X-API-Key": "secret-key"}).status_code == 200
    assert remote.post("/api/v1/wallets/tracked", params={"address": W1, "chain": "sol"}).status_code == 401
