"""Alert engine round 2: new rule kinds, per-bot settings, cooldown, priority, history and retries."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database.migrate import ensure_schema
from app.database.models import (
    AlertDelivery,
    FeedSnapshot,
    Signal,
    SmartMoneyTrade,
    TokenLifecycleEvent,
    Wallet,
    WalletCluster,
    WalletClusterMember,
)
from app.services import alert_rules, bot_crypto
from app.services import bots as svc

NOW = datetime.now(UTC)
TOKEN = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
TOK = "TokenE" + "1" * 36


@pytest.fixture(autouse=True)
def key_file(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'ae.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Outbox:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def __call__(self, bot_id, chat_id, text):
        if self.fail:
            return False
        self.sent.append((bot_id, chat_id, text))
        return True


async def setup(s, kind, params=None, settings=None, **rule_kw):
    bot = await svc.add_bot(s, "B", TOKEN)
    user = await svc.add_user(s, bot.id, "friend_one")
    user.chat_id = 4242
    if settings is not None:
        bot.settings = svc.validate_bot_settings(settings)
    rule = await svc.add_rule(s, bot.id, "r", kind, params or {}, **rule_kw)
    rule.created_at = NOW - timedelta(hours=2)
    await s.commit()
    return bot, user, rule


def trade(i, wallet, side="buy", usd=2000.0, minutes_ago=10, token=TOK, chain="sol"):
    return SmartMoneyTrade(trade_key=f"t{token}{i}{wallet}{side}", chain=chain, source="smartmoney", wallet=wallet, side=side,
                           token_address=token, token_symbol="AE", amount_usd=usd, price_usd=0.01, is_open_or_close=0,
                           traded_at=NOW - timedelta(minutes=minutes_ago))


# ---------------------------------------------------------------- validation

def test_rule_specs_validate_defaults_and_bounds():
    assert svc.validate_rule("smart_money_buy", {}) == {"min_usd": 1000.0}
    assert svc.validate_rule("multi_smart_buys", {"min_wallets": 4}) == {"min_wallets": 4, "window_minutes": 60}
    assert svc.validate_rule("lifecycle_change", {"stages": ["momentum", "declining"]}) == {"stages": ["declining", "momentum"]}
    for kind, params in (("multi_smart_buys", {"min_wallets": 1}), ("whale_accumulation", {"window_minutes": 1}), ("smart_money_buy", {"min_usd": -1}),
                         ("lifecycle_change", {"stages": ["bogus"]}), ("smart_money_sell", {"nope": 1}), ("smart_money_buy", {"min_usd": "9"})):
        with pytest.raises(svc.BotError):
            svc.validate_rule(kind, params)
    assert set(svc.RULE_KINDS) >= {"consensus_signal", "early_entry", "smart_money_buy", "smart_money_sell", "multi_smart_buys",
                                   "whale_accumulation", "whale_distribution", "wallet_cluster_activity", "lifecycle_change"}


def test_bot_settings_validation():
    ok = svc.validate_bot_settings({"networks": ["SOL", "bsc"], "alert_types": ["consensus_signal"], "min_score": 60, "min_liquidity_usd": 10000,
                                    "max_risk_score": 50, "alerts_paused": True})
    assert ok["networks"] == ["bsc", "sol"] and ok["min_score"] == 60.0 and ok["alerts_paused"] is True
    for bad in ({"nope": 1}, {"alert_types": ["bogus"]}, {"min_score": 150}, {"min_liquidity_usd": -1}, {"networks": "sol"}, {"max_risk_score": True}):
        with pytest.raises(svc.BotError):
            svc.validate_bot_settings(bad)


# ---------------------------------------------------------------- new kinds

async def test_smart_money_buy_and_sell_rules(factory):
    async with factory() as s:
        await setup(s, "smart_money_buy", {"min_usd": 1500})
        s.add_all([trade(1, "W1", usd=2000), trade(2, "W2", usd=900), trade(3, "W3", "sell", 5000), trade(4, "W4", usd=3000, minutes_ago=600)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert len(out.sent) == 1 and "SMART MONEY BUY" in out.sent[0][2] and "$2" in out.sent[0][2]


async def test_sell_rule_only_matches_sells(factory):
    async with factory() as s:
        await setup(s, "smart_money_sell", {"min_usd": 1000})
        s.add_all([trade(1, "W1", usd=2000), trade(2, "W3", "sell", 5000)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert len(out.sent) == 1 and "SMART MONEY SELL" in out.sent[0][2]


async def test_multi_buys_accumulation_and_distribution(factory):
    async with factory() as s:
        await setup(s, "multi_smart_buys", {"min_wallets": 3})
        s.add_all([trade(i, f"W{i}", usd=800, minutes_ago=10 + i) for i in range(3)] + [trade(9, "WX", usd=800, token="Other" + "2" * 36)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
        assert len(out.sent) == 1 and "3 smart wallets" in out.sent[0][2]
        assert (await alert_rules.dispatch(s, out, now=NOW + timedelta(minutes=1)))["sent"] == 0         # same bucket: no repeat

    async with factory() as s:
        acc = await svc.add_rule(s, 1, "acc", "whale_accumulation", {"min_net_usd": 2000})
        dist = await svc.add_rule(s, 1, "dist", "whale_distribution", {"min_net_usd": 2000})
        acc.created_at = dist.created_at = NOW - timedelta(hours=2)
        s.add(trade(20, "WY", "sell", 9000, token="Dump" + "3" * 37))
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW + timedelta(minutes=2))
    texts = " ".join(t for _, _, t in out.sent)
    assert "WHALE ACCUMULATION" in texts and "WHALE DISTRIBUTION" in texts


async def test_lifecycle_change_ignores_the_first_stage_and_filters_stages(factory):
    async with factory() as s:
        await setup(s, "lifecycle_change", {"stages": ["distribution"]})
        s.add_all([TokenLifecycleEvent(chain="sol", token_address=TOK, token_symbol="AE", stage="accumulation", confidence="high", at=NOW - timedelta(hours=1)),
                   TokenLifecycleEvent(chain="sol", token_address=TOK, token_symbol="AE", stage="momentum", previous_stage="accumulation",
                                       confidence="high", at=NOW - timedelta(minutes=30)),
                   TokenLifecycleEvent(chain="sol", token_address=TOK, token_symbol="AE", stage="distribution", previous_stage="momentum",
                                       confidence="medium", at=NOW - timedelta(minutes=5))])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert len(out.sent) == 1 and "momentum" in out.sent[0][2] and "distribution" in out.sent[0][2]


async def test_cluster_activity_rule_says_the_buyers_are_not_independent(factory):
    async with factory() as s:
        await setup(s, "wallet_cluster_activity", {"window_minutes": 60})
        s.add_all([WalletCluster(id=1, chain="sol", key="abc123def456", size=2, confidence="high", evidence=[], computed_at=NOW),
                   WalletClusterMember(cluster_id=1, chain="sol", wallet="W1"), WalletClusterMember(cluster_id=1, chain="sol", wallet="W2"),
                   Wallet(chain="sol", address="W1"), Wallet(chain="sol", address="W2"),
                   trade(1, "W1", usd=500), trade(2, "W2", usd=500), trade(3, "W3", usd=500)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert len(out.sent) == 1 and "not independent" in out.sent[0][2] and "2 linked wallets" in out.sent[0][2]


# ---------------------------------------------------------------- settings, priority, cooldown, retries

def signal(i, chain="sol", score=75, liquidity=90_000.0, risk=20.0, token=None):
    return Signal(signal_key=f"s{i}", chain=chain, token_address=token or f"TOK{i}" + "x" * 30, token_symbol=f"T{i}", detected_at=NOW, level="strong",
                  score=score, independent_buyers=4, entry_price=0.01, status="pending", liquidity_usd=liquidity, risk_score=risk, payload={"reasons": []})


async def test_bot_settings_filter_events_and_unknown_values_never_pass(factory):
    settings = {"networks": ["sol"], "min_score": 70, "min_liquidity_usd": 50_000, "max_risk_score": 40}
    async with factory() as s:
        await setup(s, "consensus_signal", {"min_level": "weak"}, settings)
        s.add_all([signal(1), signal(2, chain="bsc"), signal(3, score=60), signal(4, liquidity=10_000.0), signal(5, risk=80.0),
                   signal(6, liquidity=None), signal(7, risk=None)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert [t for _, _, t in out.sent if "T1" in t] and len(out.sent) == 1          # only the fully qualifying signal


async def test_alert_type_filter_and_pause(factory):
    async with factory() as s:
        bot, _, _ = await setup(s, "consensus_signal", {"min_level": "weak"}, {"alert_types": ["early_entry"]})
        s.add(signal(1))
        await s.commit()
        assert (await alert_rules.dispatch(s, Outbox(), now=NOW))["sent"] == 0              # type not allowed by the bot's settings
        await svc.update_bot_settings(s, bot.id, {"alerts_paused": True})
        assert (await alert_rules.dispatch(s, Outbox(), now=NOW))["sent"] == 0
        await svc.update_bot_settings(s, bot.id, {})
        assert (await alert_rules.dispatch(s, Outbox(), now=NOW))["sent"] == 1               # resumed


async def test_cooldown_suppresses_the_same_token_but_not_others(factory):
    async with factory() as s:
        await setup(s, "smart_money_buy", {"min_usd": 100}, cooldown_minutes=60)
        s.add(trade(1, "W1", minutes_ago=30))
        await s.commit()
        out = Outbox()
        assert (await alert_rules.dispatch(s, out, now=NOW))["sent"] == 1
        s.add_all([trade(2, "W2", minutes_ago=5), trade(3, "W3", minutes_ago=4, token="Other" + "2" * 36)])
        await s.commit()
        stats = await alert_rules.dispatch(s, out, now=NOW)
        assert stats["sent"] == 1 and stats["suppressed"] == 1 and "AE" in out.sent[-1][2]
        again = await alert_rules.dispatch(s, out, now=NOW + timedelta(minutes=1))
        assert again["sent"] == 0 and again["suppressed"] == 0                              # suppressed events are not re-evaluated
        rows = (await s.scalars(select(AlertDelivery))).all()
        assert sorted(r.status for r in rows) == ["sent", "sent", "suppressed"]


async def test_high_priority_is_marked_and_goes_first(factory):
    async with factory() as s:
        bot, user, low = await setup(s, "smart_money_buy", {"min_usd": 100}, priority="low")
        high = await svc.add_rule(s, bot.id, "h", "consensus_signal", {"min_level": "weak"}, priority="high")
        high.created_at = NOW - timedelta(hours=2)
        s.add_all([trade(1, "W1"), signal(1)])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
    assert out.sent[0][2].startswith("🚨") and "CONSENSUS SIGNAL" in out.sent[0][2] and not out.sent[1][2].startswith("🚨")
    with pytest.raises(svc.BotError):
        async with factory() as s:
            await svc.add_rule(s, 1, "x", "consensus_signal", {}, priority="urgent")


async def test_retry_backoff_gives_up_after_six_attempts_and_records_the_error(factory):
    async with factory() as s:
        await setup(s, "consensus_signal", {"min_level": "weak"})
        s.add(signal(1))
        await s.commit()
        fail = Outbox(fail=True)
        now = NOW
        gaps = []
        for _ in range(6):
            await alert_rules.dispatch(s, fail, now=now)
            row = (await s.scalars(select(AlertDelivery))).one()
            gaps.append(None if row.next_retry_at is None else round((row.next_retry_at.replace(tzinfo=UTC) - now).total_seconds() / 60))
            now = (row.next_retry_at.replace(tzinfo=UTC) if row.next_retry_at else now) + timedelta(seconds=1)
        row = (await s.scalars(select(AlertDelivery))).one()
        assert gaps == [1, 5, 30, 120, 720, None] and row.status == "dead" and row.attempts == 6 and "refused" in row.last_error
        ok = Outbox()
        assert (await alert_rules.dispatch(s, ok, now=now + timedelta(days=2)))["sent"] == 0 and ok.sent == []      # dead stays dead


async def test_a_retry_resends_the_stored_text_once(factory):
    async with factory() as s:
        await setup(s, "consensus_signal", {"min_level": "weak"})
        s.add(signal(1))
        await s.commit()
        await alert_rules.dispatch(s, Outbox(fail=True), now=NOW)
        ok = Outbox()
        stats = await alert_rules.dispatch(s, ok, now=NOW + timedelta(minutes=2))
        assert stats["retried"] == 1 and stats["sent"] == 1 and "CONSENSUS SIGNAL" in ok.sent[0][2]
        assert (await alert_rules.dispatch(s, ok, now=NOW + timedelta(minutes=3)))["sent"] == 0


async def test_events_without_a_matching_hot_snapshot_fail_a_liquidity_threshold(factory):
    async with factory() as s:
        await setup(s, "smart_money_buy", {"min_usd": 100}, {"min_liquidity_usd": 50_000})
        s.add(trade(1, "W1"))
        await s.commit()
        assert (await alert_rules.dispatch(s, Outbox(), now=NOW))["sent"] == 0          # liquidity unknown -> never passes
        s.add(FeedSnapshot(key="hot_tokens", payload=[{"chain": "sol", "address": TOK, "liquidity_usd": 80_000, "volume_usd": 1, "heat": 50}]))
        await s.commit()
        assert (await alert_rules.dispatch(s, Outbox(), now=NOW + timedelta(minutes=1)))["sent"] == 1     # known and enough


# ---------------------------------------------------------------- per-user notification preferences

def test_preference_validation_and_quiet_window_maths():
    assert svc.clean_prefs({"quiet_start": 23, "quiet_end": 7, "utc_offset": 3.5, "max_per_hour": 5}) == {
        "quiet_start": 23, "quiet_end": 7, "utc_offset": 3.5, "max_per_hour": 5}
    for bad in ({"quiet_start": 23}, {"quiet_start": 5, "quiet_end": 5}, {"quiet_start": 25, "quiet_end": 1}, {"max_per_hour": 0},
                {"utc_offset": 20}, {"colour": "red"}):
        with pytest.raises(svc.BotError):
            svc.clean_prefs(bad)
    night = {"quiet_start": 23, "quiet_end": 7, "utc_offset": 3}
    def at(h):
        return datetime(2026, 1, 1, h, 0, tzinfo=UTC)

    assert alert_rules.in_quiet_hours(night, at(21)) and alert_rules.in_quiet_hours(night, at(2))      # 00:00 and 05:00 local
    assert not alert_rules.in_quiet_hours(night, at(6)) and not alert_rules.in_quiet_hours({}, at(2))   # 09:00 local / no prefs
    assert alert_rules.prefs_block(night, "normal", at(21), 0) == "quiet"
    assert alert_rules.prefs_block(night, "high", at(21), 0) is None                                   # high priority may break quiet hours
    assert alert_rules.prefs_block({**night, "quiet_allows_high": False}, "high", at(21), 0) == "quiet"
    assert alert_rules.prefs_block({"max_per_hour": 2}, "high", at(12), 2) == "cap"                    # the cap always holds


async def test_quiet_hours_and_hourly_cap_suppress_with_a_recorded_reason(factory):
    async with factory() as s:
        bot, user, rule = await setup(s, "smart_money_buy", {"min_usd": 100}, cooldown_minutes=0)
        user.prefs = {"max_per_hour": 1}
        s.add_all([trade(1, "W1"), trade(2, "W2", token="OtherTok" + "2" * 34)])
        await s.commit()
        out = Outbox()
        stats = await alert_rules.dispatch(s, out, now=NOW)
        assert len(out.sent) == 1 and stats["suppressed"] == 1
        row = (await s.scalars(select(AlertDelivery).where(AlertDelivery.status == "suppressed"))).one()
        assert "preference: cap" in row.last_error
        user.prefs = {"quiet_start": 0, "quiet_end": 23, "utc_offset": -NOW.hour}                       # local hour is always 0 -> always quiet
        s.add(trade(3, "W3", token="ThirdTok" + "3" * 34))
        await s.commit()
        out2 = Outbox()
        await alert_rules.dispatch(s, out2, now=NOW)
        assert out2.sent == []


async def test_pick_alerts_announce_new_picks_and_report_their_results(factory):
    from app.database.models import Pick
    from app.telegram.formatter import format_picks

    async with factory() as s:
        bot, user, rule = await setup(s, "new_pick", {"min_score": 50}, cooldown_minutes=0)
        res = await svc.add_rule(s, bot.id, "res", "pick_result", {}, cooldown_minutes=0)
        res.created_at = NOW - timedelta(hours=2)
        s.add(Pick(chain="sol", token_address=TOK, token_symbol="PKX", created_at=NOW - timedelta(minutes=5), score=72, entry_price=1.0, target1=1.25, target2=1.6,
                   stop=0.82, reasons=["4 independent smart-money wallets bought"], features={}, contributions=[]))
        s.add(Pick(chain="sol", token_address="Weak" + "9" * 38, created_at=NOW - timedelta(minutes=5), score=40, entry_price=1.0, target1=1.25, target2=1.6,
                   stop=0.82, features={}))
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
        assert len(out.sent) == 1 and "RADAR PICK" in out.sent[0][2] and "Target 1" in out.sent[0][2] and "Stop" in out.sent[0][2] and "THE PLAN" in out.sent[0][2]
        pick = (await s.scalars(select(Pick).where(Pick.score == 72))).one()
        pick.status, pick.result, pick.win, pick.realised_return, pick.closed_at, pick.lesson = "closed", "stopped", False, -0.21, NOW, ["thin liquidity"]
        await s.commit()
        out2 = Outbox()
        await alert_rules.dispatch(s, out2, now=NOW)
        assert len(out2.sent) == 1 and "PICK RESULT" in out2.sent[0][2] and "Stop hit" in out2.sent[0][2] and "thin liquidity" in out2.sent[0][2]
    text = format_picks([], {"judged": 0, "model": {}})
    assert "No open pick" in text and "No pick has been judged" in text
    items = [{"symbol": "PKX", "chain": "sol", "score": 72.0, "entry_price": 1.0, "target1": 1.25, "target2": 1.6, "stop": 0.82, "target1_pct": 0.25,
              "target2_pct": 0.6, "stop_pct": -0.18, "token_address": TOK, "reasons": ["why"], "current_return": 0.05}]
    rec = {"judged": 10, "wins": 6, "win_rate": 0.6, "avg_realised_return": 0.04, "model": {"lessons": {"thin liquidity": 3}}}
    full = format_picks(items, rec)
    assert "6/10" in full and "Learned" in full and "+5%" in full and TOK in full


def test_pick_message_shows_the_plan_every_reason_the_score_breakdown_and_what_is_missing():
    from app.analyzers import picks as pk
    from app.telegram.formatter import format_pick_message, format_pick_result

    f = {"entry_price": 1.0, "liquidity_usd": 40_000.0, "market_cap_usd": 300_000, "holders": 812, "net_usd": 5000.0, "buy_usd": 6000.0, "sell_usd": 1000.0,
         "independent_buyers": 4, "consensus_score": 70, "consensus_level": "strong", "good_trader_buyers": 2, "risk_score": 15, "risk_level": "low",
         "top10_holder_rate": 0.2, "bundler_rate": 0.05, "sniper_count": 2, "history_snapshots": 6, "liquidity_trend_ok": True, "change_1h": 20.0}
    scored = pk.score_pick({**f, "history_snapshots": 0})
    lv = pk.plan_levels(1.0, 15)
    p = {"chain": "sol", "token_address": "T" * 40, "symbol": "PKX", "score": scored["score"], "entry_price": 1.0, "target1": lv["target1"], "target2": lv["target2"],
         "stop": lv["stop"], "target1_pct": 0.25, "target2_pct": 0.6, "stop_pct": -0.18, "horizon_hours": 48, "contributions": scored["contributions"], "model_version": 3}
    text = format_pick_message(p, {**f, "_missing": scored["missing"]})
    for needle in ("RADAR PICK", "THE PLAN", "Target 1", "Target 2", "Stop", "reward/risk", "WHY IT QUALIFIES", "4 independent smart-money wallets",
                   "good-trader database", "net $5", "Liquidity", "still early", "top-10 hold 20%", "Risk engine score", "HOW THE SCORE WAS BUILT",
                   "Smart-money agreement", "KEEP IN MIND", "liquidity is modest", "no data for", "Model v3", "not financial advice"):
        assert needle in text, needle
    assert len(text) < 4000
    res = format_pick_result({**p, "result": "stopped", "realised_return": -0.21, "max_price": 1.1, "min_price": 0.8, "lesson": ["thin liquidity"]})
    assert "Stop hit" in res and "-21.0%" in res and "WHAT THE RADAR LEARNS" in res and "thin liquidity" in res
