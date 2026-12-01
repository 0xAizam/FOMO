"""Token snapshots: recorded by the worker, used for liquidity-removal and holder-growth checks, alerts and the token page."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.analyzers import token_history as th
from app.analyzers.risk_checks import build_checks
from app.database.models import FeedSnapshot, TokenSnapshot, Wallet
from app.services import alert_rules, bot_crypto, token_history
from app.services import bots as bot_service
from tests.unit.test_api_v1 import Env

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TOK = "TokenH" + "1" * 36


def snap(minutes_ago, liq=None, holders=None):
    return {"at": NOW - timedelta(minutes=minutes_ago), "liquidity_usd": liq, "holders": holders}


# ---------------------------------------------------------------- analysis

def test_liquidity_removal_levels_and_unknown_without_enough_data():
    flat = [snap(120, 100_000), snap(60, 98_000), snap(0, 99_000)]
    assert th.liquidity_removal(flat, NOW)["status"] == "passed"
    potential = [snap(120, 100_000), snap(60, 90_000), snap(0, 65_000)]
    assert th.liquidity_removal(potential, NOW)["status"] == "potential"
    rug = [snap(120, 100_000), snap(60, 80_000), snap(0, 20_000)]
    r = th.liquidity_removal(rug, NOW)
    assert r["status"] == "confirmed" and r["drop"] == 0.8 and "fell 80%" in r["evidence"] and r["severity"] == "high"
    for thin in ([], [snap(0, 5)], [snap(10, 100), snap(0, 10)], [snap(20, 100), snap(10, 50), snap(0, 10)]):      # <3 points or <30 min span
        assert th.liquidity_removal(thin, NOW)["status"] == "unknown", thin
    assert th.liquidity_removal([snap(120, 0), snap(60, 0), snap(0, 0)], NOW)["status"] == "unknown"
    old = [snap(60 * 30, 1_000_000), snap(120, 10_000), snap(60, 10_000), snap(0, 10_000)]
    assert th.liquidity_removal(old, NOW)["status"] == "passed"                  # a peak older than 24h is outside the window


def test_holder_growth_flags_jumps_only():
    calm = [snap(300, holders=1000), snap(150, holders=1100), snap(0, holders=1200)]
    assert th.holder_growth(calm, NOW)["status"] == "passed"
    doubled = [snap(300, holders=500), snap(150, holders=800), snap(0, holders=1100)]
    assert th.holder_growth(doubled, NOW)["status"] == "potential" and "grew from 500 to 1,100" in th.holder_growth(doubled, NOW)["evidence"]
    hour = [snap(180, holders=1000), snap(70, holders=1000), snap(0, holders=1600)]
    assert th.holder_growth(hour, NOW)["status"] == "potential" and "last hour" in th.holder_growth(hour, NOW)["evidence"]
    tiny = [snap(300, holders=10), snap(150, holders=30), snap(0, holders=90)]
    assert th.holder_growth(tiny, NOW)["status"] == "passed"                    # small bases jump by nature: not flagged
    assert th.holder_growth([snap(0, holders=100)], NOW)["status"] == "unknown"


def test_risk_checks_use_the_history_and_stay_unknown_without_it():
    base = {"chain": "sol", "security": {}, "stats": {}, "holders": None}
    none = {c["risk_type"]: c for c in build_checks(base, None, NOW)}
    assert none["liquidity_removal"]["status"] == "unknown" and none["abnormal_holder_growth"]["status"] == "unknown"
    rug = th.summary([snap(120, 100_000, 500), snap(60, 70_000, 800), snap(0, 10_000, 1100)], NOW)
    c = {x["risk_type"]: x for x in build_checks(base, None, NOW, rug)}
    assert c["liquidity_removal"]["status"] == "confirmed" and c["liquidity_removal"]["severity"] == "high"
    assert c["abnormal_holder_growth"]["status"] == "potential" and "worker" in c["liquidity_removal"]["source"]
    thin = {x["risk_type"]: x for x in build_checks(base, None, NOW, th.summary([snap(0, 5, 5)], NOW))}
    assert thin["liquidity_removal"]["status"] == "unknown" and "snapshot" in thin["liquidity_removal"]["evidence"]


# ---------------------------------------------------------------- recording

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "k.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def hot(address=TOK, liq=90_000, holders=500, **extra):
    return {"chain": "sol", "address": address, "symbol": "HH", "price_usd": 0.5, "market_cap_usd": 1e6, "liquidity_usd": liq, "volume_usd": 5e4,
            "holders": holders, **extra}


def test_recording_is_throttled_pruned_and_skips_empty_rows(env):
    async def go(session):
        first = await token_history.record_snapshots(session, [hot(), hot("B" * 40), {"chain": "sol", "address": "C" * 40}, {"chain": None, "address": "D"}], now=NOW)
        again = await token_history.record_snapshots(session, [hot()], now=NOW + timedelta(minutes=5))        # inside the 10-minute gap
        later = await token_history.record_snapshots(session, [hot(liq=40_000)], now=NOW + timedelta(minutes=11))
        session.add(TokenSnapshot(chain="sol", token_address="OLD" * 13, at=NOW - timedelta(days=30), liquidity_usd=1))
        session.add(FeedSnapshot(key="hot_tokens", payload=[hot("E" * 40)]))
        await session.commit()
        pruned = await token_history.record_from_hot_list(session, now=NOW + timedelta(minutes=30))
        return first, again, later, pruned, len((await session.scalars(select(TokenSnapshot))).all())

    first, again, later, pruned, total = env.run(go)
    assert (first, again, later) == (2, 0, 1) and pruned == {"added": 1, "pruned": 1} and total == 4


def test_history_api_and_token_page_carry_the_series_and_the_verdicts(env):
    async def seed(session):
        for i, (liq, holders) in enumerate(((100_000, 500), (95_000, 700), (50_000, 1100), (12_000, 1500))):
            session.add(TokenSnapshot(chain="sol", token_address=TOK, at=datetime.now(UTC) - timedelta(minutes=(3 - i) * 20), liquidity_usd=liq, holders=holders,
                                      price_usd=0.5, source="hot_tokens"))
        await session.commit()

    env.run(seed)
    client = env.client()
    body = client.get(f"/api/v1/tokens/{TOK}/history").json()["data"]
    assert len(body["points"]) == 4 and body["analysis"]["liquidity_removal"]["status"] == "confirmed" and body["analysis"]["holder_growth"]["status"] == "potential"
    assert client.get("/api/v1/tokens/" + "Nope" * 9 + "/history").status_code == 404
    page_missing = client.get(f"/api/v1/tokens/{TOK}/intelligence?live=false")
    assert page_missing.status_code == 404                                       # no smart-money data: the stored-only page needs live=true
    assert client.get(f"/api/v1/tokens/{TOK}/history?hours=0").status_code == 422


def test_liquidity_drop_alert_fires_once_per_window_and_names_the_evidence(env):
    sent = []

    async def send(bot_id, chat_id, text):
        sent.append(text)
        return True

    async def go(session):
        for i, liq in enumerate((100_000, 60_000, 15_000)):
            session.add(TokenSnapshot(chain="sol", token_address=TOK, at=datetime.now(UTC) - timedelta(minutes=(2 - i) * 25 + 1), liquidity_usd=liq))
        session.add(TokenSnapshot(chain="sol", token_address="STEADY" + "2" * 34, at=datetime.now(UTC) - timedelta(minutes=2), liquidity_usd=50_000))
        bot = await bot_service.add_bot(session, "B", "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")
        user = await bot_service.add_user(session, bot.id, "friend_one")
        user.chat_id = 5
        rule = await bot_service.add_rule(session, bot.id, "liq", "liquidity_removal", {})
        rule.created_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
        first = await alert_rules.dispatch(session, send)
        second = await alert_rules.dispatch(session, send)
        return first, second

    first, second = env.run(go)
    assert first["sent"] == 1 and second["sent"] == 0 and len(sent) == 1
    assert "LIQUIDITY DROP" in sent[0] and "fell 85%" in sent[0] and "What this means" in sent[0] and "STEADY" not in sent[0]


def test_wallet_model_unaffected_by_history_tables():
    assert Wallet.__tablename__ == "wallets"
