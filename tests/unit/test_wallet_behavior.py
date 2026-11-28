from datetime import UTC, datetime, timedelta

import pytest

from app.analyzers import wallet_behavior as wb
from app.database.models import Wallet, WalletPerformance, WalletTrade
from tests.unit.test_api_v1 import Env

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def tr(side, token, usd, hours_ago, qty=10.0):
    return {"side": side, "token_address": token, "token_amount": qty, "usd_value": usd, "price_usd": usd / qty, "fee_usd": 0.0,
            "traded_at": NOW - timedelta(hours=hours_ago)}


def round_trips(n, hold_h, spacing_h, start_h=1000, usd=100):
    rows = []
    for i in range(n):
        t0 = start_h - i * spacing_h
        rows += [tr("buy", f"T{i}", usd, t0), tr("sell", f"T{i}", usd * 1.2, t0 - hold_h)]
    return rows


def test_style_needs_data_and_names_its_evidence():
    assert wb.classify_style([tr("buy", "A", 10, 1)])["style"] == "insufficient_data"
    assert wb.classify_style([tr("buy", "A", 10, 5)] * 12)["style"] == "insufficient_data"        # no closed position
    scalper = wb.classify_style(round_trips(20, hold_h=0.2, spacing_h=3))
    assert scalper["style"] == "scalper" and scalper["confidence"] == "medium" and any("median hold" in e for e in scalper["evidence"])
    assert wb.classify_style(round_trips(20, hold_h=48, spacing_h=60))["style"] == "swing"
    assert wb.classify_style(round_trips(20, hold_h=24 * 20, spacing_h=24 * 25, start_h=24 * 600))["style"] == "holder"
    assert wb.classify_style(round_trips(20, hold_h=2, spacing_h=30), early_share=0.7)["style"] == "sniper"
    assert wb.classify_style(round_trips(70, hold_h=48, spacing_h=60, start_h=5000))["confidence"] == "high"


def test_token_phases():
    rows = [tr("buy", "ACC", 100, 20), tr("buy", "ACC", 150, 10), tr("sell", "ACC", 30, 5),
            tr("sell", "DIS", 200, 30), tr("sell", "DIS", 250, 20), tr("buy", "DIS", 50, 40),
            tr("buy", "MIX", 100, 10), tr("sell", "MIX", 90, 8), tr("buy", "OLD", 500, 24 * 20)]
    phases = {p["token_address"]: p for p in wb.token_phases(rows, NOW)}
    assert phases["ACC"]["phase"] == "accumulating" and phases["ACC"]["net_usd"] == 220
    assert phases["DIS"]["phase"] == "distributing" and phases["DIS"]["net_usd"] == -400
    assert phases["MIX"]["phase"] == "neutral" and "OLD" not in phases          # outside the 7-day window


def test_behavior_change_flags_big_shifts_and_ignores_noise():
    before = round_trips(6, 5, 24, start_h=24 * 58, usd=100)
    after = round_trips(18, 5, 8, start_h=24 * 28, usd=400)
    changed = wb.behavior_change(before + after, NOW)
    assert changed["status"] == "changed"
    metrics = {c["metric"]: c for c in changed["changes"]}
    assert metrics["trades_per_day"]["direction"] == "up" and metrics["avg_buy_usd"]["ratio"] == pytest.approx(4.0, rel=0.01)
    stable = wb.behavior_change(round_trips(10, 5, 24, start_h=24 * 58) + round_trips(10, 5, 24, start_h=24 * 28), NOW)
    assert stable["status"] == "stable"
    assert wb.behavior_change(round_trips(2, 1, 10), NOW)["status"] == "insufficient_data"


def test_anomalies_use_the_wallets_own_baseline_and_no_future_data():
    baseline = round_trips(15, 3, 36, start_h=24 * 30)                      # about 1 trade every 18 h
    quiet = wb.anomalies(baseline, NOW)
    assert quiet["status"] == "none"
    burst = [tr("buy", f"B{i}", 120, 2 + i * 0.1) for i in range(25)]
    result = wb.anomalies(baseline + burst, NOW)
    assert {i["type"] for i in result["items"]} >= {"activity_burst"}
    big = wb.anomalies(baseline + [tr("buy", "BIG", 5000, 3)], NOW)
    assert any(i["type"] == "oversized_buy" and i["usd"] == 5000 for i in big["items"])
    future = wb.anomalies(baseline + [tr("buy", "F", 99999, -5)], NOW)       # after `now`: must not count
    assert future["status"] == "none"
    assert wb.anomalies(round_trips(2, 1, 10), NOW)["status"] == "insufficient_data"
    dormant = wb.anomalies(round_trips(12, 3, 6, start_h=24 * 33) + [tr("buy", f"D{i}", 100, 20 + i) for i in range(6)], NOW)
    assert any(i["type"] == "dormancy_break" for i in dormant["items"])


def test_rank_score_is_explainable_gated_and_penalises_small_samples():
    good = {"reliability": "complete", "assessment": "profitable", "tokens_closed": 40, "roi": 0.8, "token_win_rate": 0.7,
            "gross_profit_usd": 5000, "gross_loss_usd": 1500}
    small = {**good, "tokens_closed": 3, "token_win_rate": 1.0}
    a, b = wb.rank_score(good, early_score=80), wb.rank_score(small, early_score=80)
    assert a["score"] > b["score"] and set(a["components"]) == {"token_win_rate", "roi", "profit_factor", "early_entry"}
    assert wb.rank_score({**good, "reliability": "partial"})["score"] < wb.rank_score(good)["score"]
    assert wb.rank_score({**good, "reliability": "insufficient"}) is None
    assert wb.rank_score({**good, "assessment": "insufficient_data"}) is None
    assert wb.rank_score({**good, "tokens_closed": 2}) is None and wb.rank_score({**good, "roi": None}) is None
    assert 0 <= wb.rank_score({**good, "roi": 50, "token_win_rate": 1.0, "gross_loss_usd": 0}, 100)["score"] <= 100


# ---------------------------------------------------------------- API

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


def perf(wallet, closed, roi, win, reliability="complete", hours_ago=0, window="30d"):
    return WalletPerformance(chain="sol", wallet=wallet, window=window, computed_on=f"2026-11-{10 + hours_ago // 24:02d}",
                             computed_at=datetime.now(UTC) - timedelta(hours=hours_ago), reliability=reliability,
                             metrics={"assessment": "profitable", "tokens_closed": closed, "roi": roi, "token_win_rate": win,
                                      "gross_profit_usd": 3000, "gross_loss_usd": 1000, "realized_pnl_usd": 2000},
                             coverage={})


def test_ranking_endpoint_orders_by_computed_score_and_excludes_thin_data(env):
    seed(env, [Wallet(chain="sol", address="WALLETGOOD" + "1" * 30, name="Good"), Wallet(chain="sol", address="WALLETMEH" + "2" * 31),
               Wallet(chain="sol", address="WALLETTHIN" + "3" * 30),
               perf("WALLETGOOD" + "1" * 30, 40, 1.0, 0.75), perf("WALLETMEH" + "2" * 31, 30, 0.1, 0.5),
               perf("WALLETMEH" + "2" * 31, 30, 9.9, 0.99, hours_ago=30),            # an older row must not win
               perf("WALLETTHIN" + "3" * 30, 2, 5.0, 1.0)])
    body = env.client().get("/api/v1/wallets/ranking?window=30d").json()
    assert [w["name"] or w["wallet"][:10] for w in body["data"]] == ["Good", "WALLETMEH2"]
    assert body["data"][0]["rank"] == 1 and body["data"][0]["rank_score"] > body["data"][1]["rank_score"]
    assert body["meta"]["excluded_for_insufficient_data"] == 1 and body["meta"]["pagination"]["total"] == 2
    assert env.client().get("/api/v1/wallets/ranking?window=30d&min_closed_tokens=35").json()["meta"]["pagination"]["total"] == 1
    assert env.client().get("/api/v1/wallets/ranking?window=7d").json()["data"] == []
    assert env.client().get("/api/v1/wallets/ranking?window=9y").status_code == 422


def test_behavior_endpoint(env):
    w = "WALLETBEH" + "1" * 31
    now = datetime.now(UTC)
    trades = []
    for i in range(14):
        h = 24 * 20 - i * 30
        trades += [WalletTrade(trade_key=f"b{i}", chain="sol", wallet=w, token_address=f"T{i}", side="buy", token_amount=10, price_usd=10,
                               usd_value=100, fee_usd=0, traded_at=now - timedelta(hours=h)),
                   WalletTrade(trade_key=f"s{i}", chain="sol", wallet=w, token_address=f"T{i}", side="sell", token_amount=10, price_usd=12,
                               usd_value=120, fee_usd=0, traded_at=now - timedelta(hours=h - 2))]
    seed(env, [Wallet(chain="sol", address=w)] + trades)
    data = env.client().get(f"/api/v1/wallets/{w}/behavior").json()["data"]
    assert data["stored_trades"] == 28 and data["style"]["style"] in ("scalper", "swing")
    assert set(data) >= {"token_phases", "behavior_change", "anomalies", "limitations"}
    assert env.client().get("/api/v1/wallets/UNKNOWNWALLET" + "9" * 20 + "/behavior").status_code == 404
