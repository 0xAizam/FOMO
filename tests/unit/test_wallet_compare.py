"""Wallet comparison, cross-chain identity and the fixed-size signal simulation."""

from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import Signal, TraderProfile, Wallet, WalletClusterMember, WalletTrade
from app.services.wallet_compare import simulate
from tests.unit.test_api_v1 import Env

NOW = datetime.now(UTC)
EVM = "0x" + "ab" * 20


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


def trades(wallet, n=8, win=True, chain="sol"):
    rows = []
    for i in range(n):
        t0 = NOW - timedelta(days=15 - i)
        rows += [WalletTrade(trade_key=f"{wallet}b{i}", chain=chain, wallet=wallet, token_address=f"T{i}" + "x" * 30, side="buy", token_amount=10, price_usd=1,
                             usd_value=10, fee_usd=0, traded_at=t0),
                 WalletTrade(trade_key=f"{wallet}s{i}", chain=chain, wallet=wallet, token_address=f"T{i}" + "x" * 30, side="sell", token_amount=10,
                             price_usd=1.5 if win else 0.5, usd_value=15 if win else 5, fee_usd=0, traded_at=t0 + timedelta(hours=2))]
    return rows


def test_compare_wallets_puts_styles_and_results_side_by_side(env):
    a, b = "WINNER" + "1" * 34, "LOSER" + "2" * 35
    seed(env, [Wallet(chain="sol", address=a, name="Winner"), Wallet(chain="sol", address=b), *trades(a), *trades(b, win=False),
               TraderProfile(chain="sol", wallet=a, computed_on="2026-11-30", computed_at=NOW, score=72, qualifies=True, positions=8, metrics={})])
    body = env.client().get(f"/api/v1/compare/wallets?items=sol:{a},sol:{b},sol:{'GHOST' * 8}").json()["data"]
    win, lose, ghost = body
    assert win["name"] == "Winner" and win["computed_all"]["realized_pnl_usd"] == 40 and lose["computed_all"]["realized_pnl_usd"] == -40
    assert win["style"] in ("scalper", "swing") and win["stored_trades"] == 16 and win["timing_score"] == 72 and win["timing_qualifies"] is True
    assert lose["timing_score"] is None and "error" in ghost
    assert env.client().get("/api/v1/compare/wallets?items=").status_code == 422
    assert env.client().get("/api/v1/compare/wallets?items=" + ",".join(f"sol:{'W' * 40}{i}" for i in range(7))).status_code == 422


def test_identity_links_the_same_evm_key_and_shared_funders_but_says_it_is_only_evidence(env):
    seed(env, [Wallet(chain="bsc", address=EVM, name="Multi", funded_by="FUNDER1"), Wallet(chain="base", address=EVM.upper().replace("0X", "0x")),
               Wallet(chain="sol", address="SOLW" + "1" * 36, funded_by="FUNDER1"), Wallet(chain="sol", address="FUNDER1"),
               Wallet(chain="bsc", address="0x" + "cd" * 20, funded_by=EVM), WalletClusterMember(cluster_id=7, chain="bsc", wallet=EVM)])
    data = env.client().get(f"/api/v1/wallets/{EVM}/identity?chain=bsc").json()["data"]
    assert [w["chain"] for w in data["same_address_on_other_chains"]] == ["base"]
    assert [w["address"] for w in data["wallets_with_the_same_funder"]] == ["SOLW" + "1" * 36]
    assert [w["address"] for w in data["wallets_this_one_funded"]] == ["0x" + "cd" * 20] and data["cluster_key"] == 7
    assert "Evidence, not proof" in data["note"] and "Solana and EVM" in data["note"]
    solana = env.client().get(f"/api/v1/wallets/{'SOLW' + '1' * 36}/identity").json()["data"]
    assert solana["same_address_on_other_chains"] == []                                           # a Solana key is never matched to an EVM one
    assert env.client().get("/api/v1/wallets/" + "N" * 40 + "/identity").status_code == 404
    assert env.client().get(f"/api/v1/wallets/{EVM}/identity").status_code == 422                 # known on two chains: say which


def sig(i, ret, hours_ago):
    return {"detected_at": NOW - timedelta(hours=hours_ago), "token_symbol": f"T{i}", "token_address": f"T{i}" + "x" * 30, "return_24h": ret, "return_1h": None,
            "level": "strong"}


def test_simulation_math_drawdown_and_no_data_are_explicit():
    r = simulate([sig(1, 0.5, 40), sig(2, -0.3, 30), sig(3, -0.9, 20), sig(4, None, 10), sig(5, 1.0, 5)], 100, "24h", 3.0)
    assert r["positions"] == 4 and r["no_data"] == 1 and r["signals_total"] == 5 and r["wins"] == 2
    assert [c["equity_usd"] for c in r["curve"]] == [50.0, 20.0, -70.0, 30.0] and r["total_pnl_usd"] == 30.0
    assert r["max_drawdown_usd"] == -120.0 and r["best"] == 1.0 and r["worst"] == -0.9 and r["return_on_capital"] == 0.075
    assert r["worst_case_pnl_if_no_data_lost_everything_usd"] == -70.0 and r["win_rate"] == 0.5
    assert any("not guessed" in a for a in r["assumptions"]) and any("Not financial advice" in a for a in r["assumptions"])
    empty = simulate([], 100, "1h", 3.0)
    assert empty["positions"] == 0 and empty["win_rate"] is None and empty["total_pnl_usd"] == 0


def test_simulation_endpoint_uses_stored_outcomes_cost_and_level_filter(env):
    seed(env, [Signal(signal_key="a", chain="sol", token_address="A" * 40, detected_at=NOW - timedelta(days=2), level="strong", score=70, independent_buyers=3,
                      entry_price=1.0, price_24h=1.5, status="complete"),
               Signal(signal_key="b", chain="sol", token_address="B" * 40, detected_at=NOW - timedelta(days=1), level="moderate", score=45, independent_buyers=3,
                      entry_price=1.0, price_24h=0.5, status="complete"),
               Signal(signal_key="c", chain="sol", token_address="C" * 40, detected_at=NOW - timedelta(days=1), level="strong", score=70, independent_buyers=3,
                      status="nodata"),
               Signal(signal_key="old", chain="sol", token_address="D" * 40, detected_at=NOW - timedelta(days=90), level="strong", score=70, independent_buyers=3,
                      entry_price=1.0, price_24h=3.0, status="complete")])
    client = env.client()
    r = client.get("/api/v1/signals/simulate?size_usd=100&cost_pct=3&days=30").json()["data"]
    assert r["signals_total"] == 3 and r["positions"] == 2 and r["no_data"] == 1 and r["total_pnl_usd"] == pytest.approx(100 * (0.47 - 0.53), abs=0.01)
    strong = client.get("/api/v1/signals/simulate?min_level=strong&cost_pct=0").json()["data"]
    assert strong["positions"] == 1 and strong["total_pnl_usd"] == 50.0 and strong["no_data"] == 1
    assert client.get("/api/v1/signals/simulate?horizon=3d").status_code == 422
    assert client.get("/api/v1/signals/simulate?size_usd=0").status_code == 422
