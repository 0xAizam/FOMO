"""/api/v1 intelligence endpoints: consensus, lifecycle, risk engine, clusters."""

from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import TokenMeta, Wallet, WalletPerformance, WalletTrade
from tests.unit.test_api_v1 import Env, seed_trades, trade

NOW = datetime.now(UTC)
TOK = "TokenX" + "1" * 36
W = ["WalletA" + str(i) * 30 for i in range(4)]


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


def buys(wallets, minutes=(20, 40, 60, 80)):
    return [trade(TOK, w, "buy", 600, m, symbol="TKX") for w, m in zip(wallets, minutes, strict=False)]


def test_consensus_endpoint_counts_clusters_as_one_vote(env):
    seed_trades(env, buys(W))
    seed(env, [Wallet(chain="sol", address=w, funded_by="FUNDER") for w in W[:3]] + [Wallet(chain="sol", address=W[3])])
    client = env.client()
    assert client.post("/api/v1/clusters/refresh").json()["data"]["clusters"] == 1
    data = client.get(f"/api/v1/tokens/{TOK}/consensus?window=24h").json()["data"]
    c = data["consensus"]
    assert data["symbol"] == "TKX" and c["buyer_wallets"] == 4 and c["independent_buyers"] == 2
    assert sorted(c["clustered_wallets"]) == sorted(W[:3]) and c["unrated_wallets"]
    assert client.get(f"/api/v1/tokens/{'Nope' * 9}/consensus").json()["error"]["code"] == "not_found"
    assert client.get(f"/api/v1/tokens/{TOK}/consensus?window=3y").status_code == 422


def test_wallet_track_record_changes_the_weight(env):
    seed_trades(env, buys(W[:3]))
    seed(env, [WalletPerformance(chain="sol", wallet=w, window="all", computed_on="2026-11-28", computed_at=NOW,
                                 reliability="complete", metrics={"assessment": "profitable"}, coverage={}) for w in W[:3]])
    c = env.client().get(f"/api/v1/tokens/{TOK}/consensus").json()["data"]["consensus"]
    assert c["weighted_votes"] == 3 * 1.25 and c["unrated_wallets"] == []


def test_clusters_endpoints(env):
    seed(env, [Wallet(chain="sol", address=w, funded_by="F") for w in W[:2]] + [Wallet(chain="sol", address=W[2])])
    client = env.client()
    client.post("/api/v1/clusters/refresh")
    body = client.get("/api/v1/clusters?chain=sol").json()
    assert body["meta"]["pagination"]["total"] == 1
    cluster = body["data"][0]
    assert cluster["members"] == sorted(W[:2]) and cluster["confidence"] == "high" and cluster["evidence"][0]["kind"] == "shared_funder"
    mine = client.get(f"/api/v1/wallets/{W[0]}/cluster").json()["data"]
    assert mine["cluster"]["key"] == cluster["key"]
    assert client.get(f"/api/v1/wallets/{W[2]}/cluster").json()["data"]["cluster"] is None
    assert client.get("/api/v1/clusters?confidence=low").json()["meta"]["pagination"]["total"] == 0
    assert client.get("/api/v1/wallets/Unknown" + "Z" * 30 + "/cluster").status_code == 404
    client.post("/api/v1/clusters/refresh")  # replace-all: still exactly one cluster
    assert client.get("/api/v1/clusters").json()["meta"]["pagination"]["total"] == 1


def test_cluster_refresh_uses_direct_transfers_between_registered_wallets(env):
    seed(env, [Wallet(chain="sol", address=W[0]), Wallet(chain="sol", address=W[1]),
               WalletTrade(trade_key="tr1", chain="sol", wallet=W[0], token_address="T", side="transfer_out", token_amount=5,
                           counterparty=W[1], traded_at=NOW)])
    client = env.client()
    client.post("/api/v1/clusters/refresh")
    assert client.get("/api/v1/clusters").json()["data"][0]["evidence"][0]["kind"] == "direct_transfer"


def test_lifecycle_from_stored_data_and_live_enrichment(env, monkeypatch):
    rows = buys(W[:3])
    rows += [trade(TOK, W[3], "sell", 900, 15, symbol="TKX")]
    seed_trades(env, rows)
    seed(env, [TokenMeta(chain="sol", address=TOK, created_at=NOW - timedelta(hours=3))])
    data = env.client().get(f"/api/v1/tokens/{TOK}/lifecycle").json()["data"]
    assert data["chain"] == "sol" and data["stage"] in ("early_discovery", "distribution", "consolidation", "accumulation")
    assert "liquidity_usd" in data["missing_inputs"] and data["live"] is False
    assert env.client().get("/api/v1/tokens/" + "Nope" * 9 + "/lifecycle").json()["error"]["code"] == "not_found"

    async def fake_inspect(address, chain):
        return {"chain": "sol", "address": TOK, "price_usd": 0.001, "liquidity_usd": 400.0, "volume_24h_usd": 10.0,
                "created_at": None}

    monkeypatch.setattr("app.api.v1.intelligence._inspect", fake_inspect)
    live = env.client().get(f"/api/v1/tokens/{TOK}/lifecycle?live=true").json()["data"]
    assert live["stage"] == "inactive" and live["live"] is True  # liquidity under $1k


def test_risk_engine_combines_live_report_with_stored_smart_money(env, monkeypatch):
    seed_trades(env, buys(W[:2]) + [trade(TOK, W[2], "sell", 800, 10), trade(TOK, W[3], "sell", 800, 12)])

    async def fake_inspect(address, chain):
        return {"chain": "sol", "address": TOK, "symbol": "TKX", "created_at": None, "liquidity_usd": 80_000.0,
                "market_cap_usd": 800_000.0, "volume_24h_usd": 50_000.0, "change": {"1h": 3.0},
                "gate": {"status": "ok", "reasons": []}, "security": {"buy_tax": 0, "sell_tax": 0}, "holders": None}

    monkeypatch.setattr("app.api.v1.intelligence._inspect", fake_inspect)
    data = env.client().get(f"/api/v1/tokens/{TOK}/risk-engine").json()["data"]
    assert set(data["groups"]) == {"contract", "liquidity_market", "holders", "smart_money"}
    assert data["groups"]["holders"]["level"] == "unknown" and data["coverage"] == 0.75
    assert data["groups"]["smart_money"]["level"] != "unknown" and data["limitations"]
    assert data["level"] != "critical" and any("holders" in n for n in data["notes"])
