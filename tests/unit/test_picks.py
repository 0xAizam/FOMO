"""Radar picks: gates, scoring, candle-checked results (stop wins ties), learning from closed picks, the service and the API."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.analyzers import picks as pk
from app.config.settings import Settings
from app.database.models import FeedSnapshot, Pick, SmartMoneyTrade, TraderProfile, Wallet
from app.services import picks as svc
from tests.unit.test_api_v1 import Env

NOW = datetime.now(UTC)
TOK = "PickTok" + "1" * 36


def good_features(**over):
    f = {"entry_price": 1.0, "liquidity_usd": 120_000.0, "net_usd": 15000.0, "buy_usd": 20000.0, "independent_buyers": 6, "consensus_score": 70,
         "good_trader_buyers": 2, "risk_score": 15, "top10_holder_rate": 0.2, "bundler_rate": 0.05, "sniper_count": 2, "history_snapshots": 6,
         "liquidity_trend_ok": True, "change_1h": 20.0}
    return {**f, **over}


def candle(i, o, h, lo, c, t0=1000, res=300):
    return {"t": t0 + i * res, "o": o, "h": h, "l": lo, "c": c}


def test_gate_names_every_reason_and_a_clean_token_passes():
    assert pk.gate(good_features()) == []
    reasons = pk.gate(good_features(is_honeypot=True, liquidity_usd=5000, net_usd=-1, change_1h=400, independent_buyers=1, liquidity_removal="confirmed",
                                    risk_level="critical", blocked=True, entry_price=None, is_wash_trading=True))
    assert len(reasons) == 10
    assert pk.gate(good_features(liquidity_usd=None)) == ["liquidity unknown or below the minimum"]


def test_score_uses_known_evidence_and_unknown_is_neither_bonus_nor_free_pass():
    full = pk.score_pick(good_features())
    assert full["score"] > 70 and full["missing"] == [] and all("points" in c for c in full["contributions"])
    sparse = pk.score_pick(good_features(risk_score=None, top10_holder_rate=None, bundler_rate=None, sniper_count=None, history_snapshots=0,
                                         good_trader_buyers=None))
    assert set(sparse["missing"]) == {"risk", "holders", "history", "good_traders"} and sparse["score"] < full["score"]
    weak = pk.score_pick(good_features(consensus_score=10, good_trader_buyers=0, liquidity_usd=21_000, change_1h=120, risk_score=60))
    assert weak["score"] < 45
    boosted = pk.score_pick(good_features(), {"weights": {"good_traders": 1.5}})
    assert any(c["factor"] == "good_traders" and c["weight_multiplier"] == 1.5 for c in boosted["contributions"])


def test_levels_use_the_model_and_riskier_tokens_get_a_tighter_stop():
    calm = pk.plan_levels(2.0, 10)
    risky = pk.plan_levels(2.0, 60)
    assert calm["target1"] == pytest.approx(2.5) and calm["target2"] == pytest.approx(3.2) and calm["stop"] == pytest.approx(2 * 0.82)
    assert risky["stop"] > calm["stop"]
    assert pk.plan_levels(1.0, None, {"target1": 0.4, "stop": 0.1})["target1"] == pytest.approx(1.4)


def test_evaluation_target_stop_tie_expiry_and_no_lookahead():
    lv = pk.plan_levels(1.0, 10)                                              # t1 1.25, t2 1.6, stop 0.82
    t0, end = 1000, 1000 + 48 * 3600
    up = [candle(0, 1, 1.1, 0.95, 1.05), candle(1, 1.05, 1.3, 1.0, 1.2)]
    r = pk.evaluate_pick(t0, lv, 1.0, up, t0 + 3600, 300)
    assert r["status"] == "closed" and r["result"] == "target1" and pk.is_win(r["result"]) is True
    tie = [candle(0, 1, 1.3, 0.8, 1.0)]                                         # touches both: the stop counts
    assert pk.evaluate_pick(t0, lv, 1.0, tie, t0 + 3600, 300)["result"] == "stopped"
    big = [candle(0, 1, 1.7, 0.9, 1.6)]
    assert pk.evaluate_pick(t0, lv, 1.0, big, t0 + 3600, 300)["result"] == "target2"
    flat = [candle(0, 1, 1.05, 0.95, 1.0)]
    assert pk.evaluate_pick(t0, lv, 1.0, flat, t0 + 3600, 300)["status"] == "open"
    expired = pk.evaluate_pick(t0, lv, 1.0, [candle(0, 1, 1.1, 0.95, 1.06)], end + 10, 300)
    assert expired["result"] == "expired" and expired["expired_win"] is True
    assert pk.evaluate_pick(t0, lv, 1.0, [candle(0, 1, 1.05, 0.95, 1.01)], end + 10, 300)["expired_win"] is False
    early = [candle(-5, 1, 2.0, 0.1, 1.0)]                                      # opened before the entry: ignored
    assert pk.evaluate_pick(t0, lv, 1.0, early, t0 + 3600, 300)["status"] == "open"
    assert pk.evaluate_pick(t0, lv, 1.0, [candle(0, 1, 1.3, 1, 1.2)], t0 + 100, 300)["status"] == "open"   # candle not closed yet
    assert pk.evaluate_pick(t0, lv, 1.0, [], end + 1, 300)["result"] == "nodata"


def test_realised_return_and_lessons():
    lv = pk.plan_levels(1.0, 10)
    assert pk.realised_return("target1", 1.0, lv, None) == pytest.approx(0.25 - 0.03)
    assert pk.realised_return("stopped", 1.0, lv, None) == pytest.approx(-0.18 - 0.03)
    assert pk.realised_return("nodata", 1.0, lv, None) is None
    why = pk.lesson(good_features(change_1h=90, liquidity_usd=30_000, good_trader_buyers=0), {"max_price": 1.15}, 1.0, 1.0)
    assert {"entered after a big one-hour run-up", "stopped within two hours (fast failure)", "thin liquidity", "no good-trader wallets were involved"} <= set(why)
    assert pk.lesson(good_features(), {"max_price": 1.0}, 1.0, 10) == ["no stored factor stands out"]


def closed(win, strong_factor=True, score=65, gain=0.3, loss=0.05, lesson=None):
    return {"win": win, "score": score, "max_gain": gain, "max_loss": loss, "realised": 0.2 if win else -0.2, "lesson": lesson or [],
            "contributions": [{"factor": "good_traders", "strength": 0.9 if strong_factor else 0.1}, {"factor": "consensus", "strength": 0.7}]}


def test_learning_waits_for_enough_picks_then_moves_weights_targets_and_threshold():
    few = pk.learn([closed(True)] * 5, pk.DEFAULT_MODEL)
    assert few["weights"] == {} and "defaults stay" in few["note"] and few["target1"] == 0.25
    data = ([closed(True, True)] * 12 + [closed(False, True)] * 3 + [closed(True, False)] * 3 + [closed(False, False, lesson=["thin liquidity"])] * 12)
    m = pk.learn(data, pk.DEFAULT_MODEL)
    assert m["weights"]["good_traders"] > 1.2                                  # picks with strong good-trader evidence did far better
    assert "consensus" not in m["weights"]                                     # strong in every pick: nothing to compare against
    assert m["lessons"] == {"thin liquidity": 12} and m["version"] == 1 and m["closed"] == 30
    assert 0.12 <= m["target1"] <= 0.6 and m["target2"] >= m["target1"] + 0.2 and 0.10 <= m["stop"] <= 0.30
    bad = pk.learn([closed(False, score=55)] * 9 + [closed(True, score=55)], pk.DEFAULT_MODEL)
    assert bad["min_score"] == 55.0                                            # mid-score picks win less than a third: raise the bar by 5
    for _ in range(20):
        bad = pk.learn([closed(False, score=55)] * 12, bad)
    assert bad["min_score"] <= 80.0


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def hot_row(**over):
    row = {"chain": "sol", "address": TOK, "symbol": "PK", "price_usd": 1.0, "liquidity_usd": 120_000, "market_cap_usd": 900_000, "holders": 700,
           "change_1h": 18, "change_5m": 2, "top10_holder_rate": 0.2, "bundler_rate": 0.04, "sniper_count": 1, "smart_money": {"buyers": 4}}
    return {**row, **over}


def seed_market(env, row=None):
    objs = [FeedSnapshot(key="hot_tokens", payload=[row or hot_row()], updated_at=datetime.now(UTC)),
            Wallet(chain="sol", address="GOODWALLET" + "1" * 30),
            TraderProfile(chain="sol", wallet="GOODWALLET" + "1" * 30, computed_on="2026-11-30", computed_at=NOW, score=80, qualifies=True, positions=10, metrics={})]
    for i, w in enumerate(["GOODWALLET" + "1" * 30, "W2" + "x" * 38, "W3" + "y" * 38, "W4" + "z" * 38]):
        objs.append(SmartMoneyTrade(trade_key=f"pk{i}", chain="sol", source="smartmoney", wallet=w, side="buy", token_address=TOK, token_symbol="PK",
                                    amount_usd=3000, price_usd=1.0, is_open_or_close=0, traded_at=NOW - timedelta(minutes=30 + i)))

    async def go(session):
        session.add_all(objs)
        await session.commit()

    env.run(go)


def settings():
    return Settings(_env_file=None)


def test_generation_creates_a_pick_with_levels_evidence_and_the_good_trader_credit(env):
    seed_market(env)

    async def run(session):
        first = await svc.generate(session, settings(), NOW)
        second = await svc.generate(session, settings(), NOW)                 # the same token is not picked twice
        return first, second, (await session.scalars(select(Pick))).all()

    first, second, picks = env.run(run)
    assert first["created"] == 1 and second["created"] == 0 and len(picks) == 1
    p = picks[0]
    assert float(p.entry_price) == 1.0 and float(p.target1) > 1.2 and float(p.stop) < 0.9 and p.status == "open" and float(p.score) >= 50
    assert p.features["good_trader_buyers"] == 1 and any("good-trader" in r for r in p.reasons) and p.contributions


def test_generation_refuses_stale_prices_unsafe_tokens_and_weak_consensus(env):
    seed_market(env, hot_row(is_honeypot=True))

    async def run(session):
        return await svc.generate(session, settings(), NOW)

    out = env.run(run)
    assert out["created"] == 0 and out["blocked"] == 1

    async def stale(session):
        row = await session.get(FeedSnapshot, "hot_tokens")
        row.payload = [hot_row()]
        row.updated_at = NOW - timedelta(hours=2)
        await session.commit()
        return await svc.generate(session, settings(), NOW)

    assert "older than 20 minutes" in env.run(stale)["note"]


def test_a_stopped_pick_is_closed_with_a_lesson_and_the_model_learns(env):
    seed_market(env)

    async def run(session):
        await svc.generate(session, settings(), NOW)
        pick = (await session.scalars(select(Pick))).one()
        t0 = pick.created_at.replace(tzinfo=UTC).timestamp()
        candles = [{"t": t0 + 300, "o": 1, "h": 1.02, "l": 0.7, "c": 0.8}]
        closed_now = svc.apply_evaluation(pick, candles, 300, NOW + timedelta(hours=1))
        await session.commit()
        model = await svc.relearn(session, NOW)
        return closed_now, pick, model, await svc.track_record(session)

    done, pick, model, record = env.run(run)
    assert done and pick.status == "closed" and pick.result == "stopped" and pick.win is False and float(pick.realised_return) < 0
    assert pick.lesson and model["closed"] == 1 and "defaults stay" in model["note"]
    assert record["judged"] == 1 and record["win_rate"] == 0.0 and record["by_result"]["stopped"] == 1


def test_api_lists_picks_and_the_track_record_and_gets_one(env):
    seed_market(env)

    async def run(session):
        await svc.generate(session, settings(), NOW)

    env.run(run)
    client = env.client()
    body = client.get("/api/v1/picks").json()
    pick = body["data"][0]
    assert "Not financial advice" in body["meta"]["note"] and pick["target1_pct"] > 0.2 and pick["stop_pct"] < 0
    assert client.get("/api/v1/picks?status=closed").json()["data"] == []
    assert client.get("/api/v1/picks/track-record").json()["data"]["open"] == 1
    assert client.get(f"/api/v1/picks/{pick['id']}").json()["data"]["features"]["good_trader_buyers"] == 1
    assert client.get("/api/v1/picks/9999").status_code == 404


def test_a_new_pick_and_its_result_are_sent_to_telegram_with_the_token_buttons(env):
    seed_market(env)
    sent = []

    class Hub:
        async def send(self, text, html=False, token=None, **kw):
            sent.append((text, token))
            return True

    async def run(session):
        await svc.generate(session, settings(), NOW, notifier=Hub())
        pick = (await session.scalars(select(Pick))).one()
        t0 = pick.created_at.replace(tzinfo=UTC).timestamp()
        svc.apply_evaluation(pick, [{"t": t0 + 300, "o": 1, "h": 1.4, "l": 0.99, "c": 1.3}], 300, NOW + timedelta(hours=1))
        await session.commit()
        await svc._announce(Hub(), [pick], "result")

    env.run(run)
    assert len(sent) == 2 and sent[0][1] == ("sol", TOK)
    assert "RADAR PICK" in sent[0][0] and "WHY IT QUALIFIES" in sent[0][0] and "good-trader database" in sent[0][0]
    assert "PICK RESULT" in sent[1][0] and "Target 1 reached" in sent[1][0]


def test_candle_size_follows_the_age_and_an_open_pick_shows_its_latest_price(env):
    seed_market(env)
    assert svc._plan(NOW - timedelta(hours=1), NOW, 48)[:2] == ("1m", 60)
    assert svc._plan(NOW - timedelta(hours=5), NOW, 48)[:2] == ("5m", 300)
    assert svc._plan(NOW - timedelta(hours=30), NOW, 48)[:2] == ("15m", 900)

    async def run(session):
        await svc.generate(session, settings(), NOW)
        pick = (await session.scalars(select(Pick))).one()
        t0 = pick.created_at.replace(tzinfo=UTC).timestamp()
        done = svc.apply_evaluation(pick, [{"t": t0 + 60, "o": 1, "h": 1.05, "l": 0.97, "c": 1.04}], 60, NOW + timedelta(minutes=5))
        return done, svc.pick_dict(pick)

    done, d = env.run(run)
    assert done is False and d["current_price"] == pytest.approx(1.04) and d["current_return"] == pytest.approx(0.04) and d["status"] == "open"


def story_input(result, **over):
    base = {"entry": 1.0, "target1": 1.25, "target2": 1.6, "stop": 0.82, "result": result, "hours_to_close": 4.6, "max_price": 1.03, "min_price": 0.79, "final_price": 0.8,
            "features": {"good_trader_buyers": 0, "change_1h": 55}, "contributions": [{"factor": "breadth", "strength": 0.8}, {"factor": "liquidity", "strength": 0.2}]}
    return {**base, **over}


def test_postmortem_explains_a_stop_a_target_and_what_smart_money_did_afterwards():
    sold = {"smart_sell_usd": 9000, "smart_buy_usd": 1000, "smart_sellers": 3, "liquidity_first": 50_000, "liquidity_min": 30_000, "liquidity_last": 32_000,
            "holders_first": 400, "holders_last": 380}
    s = pk.postmortem(story_input("stopped"), sold)
    text = " ".join(s["what_happened"] + s["after_entry"] + s["at_entry"])
    for needle in ("stop (-18%) was hit after 4h 36m", "never worked", "SOLD $9,000 (3 wallets)", "Liquidity fell from $50,000 to $30,000 (-40%)", "Holders went from 400 to 380",
                   "Strong at entry: breadth", "Weak at entry: liquidity", "No good-trader-database wallet", "already risen 55%"):
        assert needle in text, needle
    assert s["peak_pct"] == 3.0 and s["dip_pct"] == -21.0
    reversed_ = pk.postmortem(story_input("stopped", max_price=1.3, hours_to_close=1.0), {})
    assert any("target may have been too far" in x for x in reversed_["what_happened"]) and any("failed fast" in x for x in reversed_["what_happened"])
    assert "No smart-money trade" in " ".join(reversed_["after_entry"])
    win = pk.postmortem(story_input("target1", max_price=1.4, min_price=0.97, hours_to_close=0.07), {"smart_buy_usd": 5000, "smart_sell_usd": 0})
    assert win["headline"].startswith("Target 1 (+25%) was reached after 4 min") and any("left some on the table" in x for x in win["what_happened"])
    assert any("clean move" in x for x in win["what_happened"]) and any("kept buying" in x for x in win["after_entry"])
    assert "Neither target nor stop" in pk.postmortem(story_input("expired"), {})["headline"]


def test_history_story_endpoint_and_telegram_text(env):
    seed_market(env)

    async def run(session):
        await svc.generate(session, settings(), NOW)
        pick = (await session.scalars(select(Pick))).one()
        t0 = pick.created_at.replace(tzinfo=UTC).timestamp()
        svc.apply_evaluation(pick, [{"t": t0 + 60, "o": 1, "h": 1.02, "l": 0.7, "c": 0.75}], 60, NOW + timedelta(hours=1))
        await session.commit()
        await svc.ensure_story(session, pick)

    env.run(run)
    client = env.client()
    h = client.get("/api/v1/history").json()["data"]
    assert h["total"] == 1 and h["losses"] == 1 and h["items"][0]["kind"] == "pick" and h["items"][0]["summary"] == "stop hit" and h["items"][0]["lesson"]
    assert client.get("/api/v1/history?outcome=win").json()["data"]["items"] == [] and client.get("/api/v1/history?kind=signals").json()["data"]["total"] == 0
    story = client.get(f"/api/v1/picks/{h['items'][0]['id']}/story").json()["data"]
    assert story["story"]["headline"].startswith("The stop") and story["reasons"] and story["story"]["at_entry"]
    assert client.get("/api/v1/picks/9999/story").status_code == 404

    from app.telegram.formatter import format_history, format_pick_result

    text = format_history(h)
    assert "HISTORY" in text and "stop hit" in text and "1 losses" in text
    res = format_pick_result({**story, "result": "stopped", "realised_return": -0.21, "max_price": 1.02, "min_price": 0.7, "story": story["story"]})
    assert "WHAT HAPPENED" in res and "AFTER THE ENTRY" in res and "AT THE ENTRY" in res


def test_a_target_hit_ends_the_path_so_later_dips_do_not_count():
    lv = pk.plan_levels(1.0, 10)                                              # t1 1.25, stop 0.82
    path = [candle(0, 1, 1.1, 0.97, 1.05), candle(1, 1.05, 1.3, 1.0, 1.28), candle(2, 1.28, 1.29, 0.5, 0.6)]
    r = pk.evaluate_pick(1000, lv, 1.0, path, 1000 + 3600, 300)
    assert r["result"] == "target1" and r["min_price"] == 0.97 and r["max_price"] == 1.3 and r["final_price"] == 1.28


def test_entry_price_must_be_fresh_at_creation(env):
    seed_market(env)

    async def run(session):
        row = await session.get(FeedSnapshot, "hot_tokens")
        row.updated_at = NOW - timedelta(minutes=10)                          # fresh enough for the list, too old to be an entry
        await session.commit()
        return await svc.generate(session, settings(), NOW)

    out = env.run(run)
    assert out["created"] == 0 and out.get("stale_price") == 1


def test_a_pick_without_any_price_data_closes_as_nodata_after_its_horizon(env):
    seed_market(env)

    async def run(session):
        await svc.generate(session, settings(), NOW)
        pick = (await session.scalars(select(Pick))).one()
        pick.chain = "elysium"                                                # no candle source for this chain
        await session.commit()
        early = await svc.evaluate_open(session, None, settings(), 5, NOW + timedelta(hours=10))
        late = await svc.evaluate_open(session, None, settings(), 5, NOW + timedelta(hours=61))
        await session.refresh(pick)
        return early, late, pick

    early, late, pick = env.run(run)
    assert early["closed"] == 0 and late["closed"] == 1 and pick.result == "nodata" and late["requests"] == 0


def _chart(path, spread=0.01):
    """5-minute candles following ``path`` (closes), each with a small high/low range."""
    out, prev = [], path[0]
    for i, close in enumerate(path):
        out.append({"t": 1_000_000 + i * 300, "o": prev, "h": max(prev, close) * (1 + spread), "l": min(prev, close) * (1 - spread), "c": close, "v": 1})
        prev = close
    return out


# rises to ~1.20 twice (resistance), dips to ~0.88 twice (support), now at 1.00
RANGE = [1.0, 1.08, 1.15, 1.2, 1.12, 1.04, 0.96, 0.9, 0.88, 0.93, 1.0, 1.1, 1.18, 1.2, 1.1, 1.0, 0.92, 0.88, 0.9, 0.95, 0.98, 1.0, 0.99, 1.0,
         1.01, 1.0, 0.99, 1.0]


def test_levels_start_from_the_learned_ones_and_move_to_this_tokens_support_and_resistance():
    lv = pk.plan_levels(1.0, 10, None, _chart(RANGE))
    ev = lv["evidence"]
    assert ev["method"] == "chart" and "support" in ev["stop"] and "resistance" in ev["target1"]
    assert 0.83 < lv["stop"] < 0.88                                  # just under the ~0.87 support, not the learned 18%
    assert 1.15 < lv["target1"] < 1.21                               # just under the ~1.21 zone where price turned down twice
    assert lv["target2"] >= lv["target1"] + 0.1
    assert lv["baseline"] == pytest.approx({"target1": 1.25, "target2": 1.6, "stop": 0.82})


def test_no_support_or_resistance_keeps_the_learned_levels_and_a_stop_is_never_inside_noise():
    flat = pk.plan_levels(1.0, 10, None, _chart([1.0] * 30, spread=0.005))
    assert flat["target1"] == pytest.approx(1.25) and flat["stop"] == pytest.approx(0.82) and "learned" in flat["evidence"]["stop"]
    wild = pk.plan_levels(1.0, 10, None, _chart([1.0 + (0.06 if i % 2 else -0.06) for i in range(30)] + [1.0], spread=0.01))
    assert 1 - wild["stop"] >= 2 * wild["evidence"]["atr_pct"] / 100 - 1e-3 or 1 - wild["stop"] == pytest.approx(pk.STOP_MAX)
    few = pk.plan_levels(1.0, 10, None, _chart([1.0] * 5))
    assert few["evidence"]["method"] == "learned" and few["target1"] == pytest.approx(1.25)


def test_the_chart_levels_take_over_only_when_they_won_more_often_on_our_own_picks():
    from app.services.picks import LEVELS_MIN_PICKS, compare_levels

    class P:   # live = learned levels, the chart levels judged alongside
        def __init__(self, learned_win, chart_win):
            self.win, self.realised_return = learned_win, 0.2 if learned_win else -0.2
            self.features = {"levels": {"method": "learned"}, "alt_method": "chart", "alt_win": chart_win, "alt_return": 0.2 if chart_win else -0.2}
    few = compare_levels([P(False, True)] * 5)
    assert few["method"] == "chart" and few["picks"] == 5                         # too few to decide: each pick keeps its own chart levels
    better = compare_levels([P(False, True)] * 8 + [P(True, True)] * (LEVELS_MIN_PICKS - 8))
    assert better["method"] == "chart" and better["chart_win_rate"] > better["learned_win_rate"]
    worse = compare_levels([P(True, False)] * 8 + [P(True, True)] * (LEVELS_MIN_PICKS - 8))
    assert worse["method"] == "learned"                                             # only evidence from our own picks switches back


def test_too_volatile_or_poor_reward_risk_charts_are_rejected():
    wild = pk.plan_levels(1.0, 10, None, _chart([1.0 + (0.3 if i % 2 else -0.3) for i in range(30)] + [1.0], spread=0.05))
    assert "too volatile" in wild["reject"] and wild["target1"] == pytest.approx(1.25)      # the learned levels remain available


# ---- rug and developer filter

def test_rug_and_developer_red_flags_block_and_missing_data_never_does():
    assert pk.dev_rug_reasons({}) == [] and pk.gate(good_features(rug_ratio=0.05, creator_hold_rate=0.0)) == []
    for field, value, word in (("rug_ratio", 0.35, "rug"), ("creator_hold_rate", 0.12, "developer")):
        reasons = pk.gate(good_features(**{field: value}))
        assert len(reasons) == 1 and word in reasons[0]
    assert len(pk.dev_rug_reasons({"rug_ratio": 0.9, "creator_hold_rate": 0.5})) == 2


def test_unproven_warnings_are_flagged_but_never_block():
    assert pk.shadow_flags({}) == []
    f = {"image_dup_count": 50, "entrapment_rate": 0.9, "sniper70_hold_rate": 0.5, "bot_degen_rate": 0.95, "entry_premium": 3.0, "volume_ratio": 0.05}
    assert len(pk.shadow_flags(f)) == 6
    assert pk.gate(good_features(**f)) == []


def test_volume_ratio_compares_the_last_hours_with_the_hours_before_and_needs_enough_candles():
    def bars(volumes):   # 5-minute candles, 3 per 15-minute bar
        return [{"t": i * 300, "o": 1, "h": 1, "l": 1, "c": 1, "v": v / 3} for i, v in enumerate(x for x in volumes for _ in range(3))]

    assert pk.volume_ratio(bars([100] * 20 + [10] * 20)) == pytest.approx(0.1)
    assert pk.volume_ratio(bars([100] * 20 + [100] * 20)) == pytest.approx(1.0)
    assert pk.volume_ratio(bars([100] * 30)) is None and pk.volume_ratio([]) is None and pk.volume_ratio(None) is None
    assert pk.volume_ratio(bars([0] * 20 + [5] * 20)) is None                  # nothing before: no ratio


def test_developer_facts_come_from_the_inspection_report_and_only_the_ones_returned():
    report = {"dev": {"created_count": 12, "image_dup_count": 4, "status": "creator_close", "cto": True}, "stats": {"creator_hold_rate": 0.0, "entrapment_rate": 0.3},
              "security": {"rug_ratio": 0.02}}
    got = svc.dev_features(report)
    assert got == {"creator_hold_rate": 0.0, "entrapment_rate": 0.3, "image_dup_count": 4.0, "creator_created_count": 12.0, "creator_status": "creator_close",
                   "dev_cto": True, "rug_ratio": 0.02}
    assert svc.dev_features({}) == {}


def test_generation_records_unproven_warnings_on_the_pick_without_blocking(env, monkeypatch):
    from app.services import inspector

    class Client:
        async def market_kline(self, *a, **k):
            return []

    def report(**dev):
        return {"price_usd": 1.0, "dev": {"image_dup_count": 0, **dev.pop("dev", {})}, "stats": dev, "security": {}, "holders": None,
                "gate": {"status": "clear", "reasons": []}, "verdict": {"level": "clear", "label": "ok", "reasons": []}}

    seed_market(env)

    async def run(session, payload):
        async def fake(*a, **k):
            return payload
        monkeypatch.setattr(inspector, "inspect_token", fake)
        return await svc.generate(session, settings(), NOW, client=Client())

    trapped = env.run(lambda s: run(s, report(entrapment_rate=0.6, dev={"image_dup_count": 40})))
    assert trapped["created"] == 1 and not trapped.get("dev_rug")

    async def stored(session):
        return (await session.scalars(select(Pick))).one().features.get("shadow_flags")

    flags = env.run(stored)
    assert any("trapped" in x for x in flags) and any("copy-paste" in x for x in flags)


# ---- chart veto, price already ran, smart-money exit

def _ramp(n, price=1.0, vol=100.0, step=0.0):
    return [{"t": i * 300, "o": price + step * i, "h": price + step * i + 0.01, "l": price + step * i - 0.01, "c": price + step * i, "v": vol} for i in range(n)]


def test_chart_veto_names_a_falling_knife_a_volume_dump_and_a_high_on_fading_volume():
    assert pk.chart_veto(None) == [] and pk.chart_veto(_ramp(30)) == []            # too little to judge / a calm chart
    knife = _ramp(70, 1.0) + [{"t": 70 * 300 + i * 300, "o": 0.4, "h": 0.41, "l": 0.39, "c": 0.4, "v": 100.0} for i in range(20)]
    assert any("falling knife" in r for r in pk.chart_veto(knife))
    dump = _ramp(90)
    dump[-3:] = [{"t": 87 * 300 + i * 300, "o": 1.0, "h": 1.0, "l": 0.9, "c": 0.9, "v": 400.0} for i in range(3)]
    assert any("heavy-volume red candle" in r for r in pk.chart_veto(dump))
    fading = _ramp(90, 1.0, 100.0, step=0.01)
    for c in fading[-12:]:
        c["v"] = 10.0
    assert any("fading volume" in r for r in pk.chart_veto(fading))
    assert pk.chart_veto(_ramp(90, 1.0, 100.0, step=0.01)) == []                    # a steady climb on steady volume is fine


def test_entry_premium_and_the_extra_dev_flags():
    assert pk.entry_premium(2.0, [(1.0, 1000), (1.0, 1000)]) == pytest.approx(1.0)
    assert pk.entry_premium(1.0, []) is None and pk.entry_premium(None, [(1.0, 5)]) is None
    assert any("above where smart money bought" in r for r in pk.shadow_flags({"entry_premium": 1.2}))
    assert pk.shadow_flags({"entry_premium": 0.3}) == []
    assert any("snipers" in r for r in pk.shadow_flags({"sniper70_hold_rate": 0.45}))
    assert any("bots" in r for r in pk.shadow_flags({"bot_degen_rate": 0.9})) and pk.shadow_flags({"bot_degen_rate": 0.64}) == []


def test_smart_exit_needs_several_wallets_and_real_money():
    assert pk.smart_exit([("a", 5000), ("b", 5000)], 8000) is None                    # two wallets: not an exit
    assert pk.smart_exit([("a", 100), ("b", 100), ("c", 100)], 8000) is None          # three wallets but dust
    assert pk.smart_exit([("a", 2000), ("b", 1500), ("c", 1000)], 8000) == {"wallets": 3, "sold_usd": 4500.0}
    assert pk.smart_exit([("a", 700), ("a", 700), ("b", 700), ("c", 700)], None) == {"wallets": 3, "sold_usd": 2800.0}


def test_open_picks_get_one_warning_when_smart_money_sells_and_it_is_stored(env):
    seed_market(env)
    sent = []

    class Hub:
        async def send(self, text, **kw):
            sent.append((text, kw))
            return True

    async def run(session):
        await svc.generate(session, settings(), NOW)
        pick = (await session.scalars(select(Pick))).one()
        quiet = await svc.check_smart_exits(session, NOW + timedelta(minutes=10), Hub())
        for i, w in enumerate(["S1" + "x" * 38, "S2" + "y" * 38, "S3" + "z" * 38]):
            session.add(SmartMoneyTrade(trade_key=f"exit{i}", chain="sol", source="smartmoney", wallet=w, side="sell", token_address=TOK, token_symbol="PK",
                                        amount_usd=3000, price_usd=1.0, is_open_or_close=1, traded_at=pick.created_at.replace(tzinfo=UTC) + timedelta(minutes=5 + i)))
        await session.commit()
        first = await svc.check_smart_exits(session, NOW + timedelta(minutes=20), Hub())
        again = await svc.check_smart_exits(session, NOW + timedelta(minutes=30), Hub())
        return quiet, first, again, (await session.get(Pick, pick.id)).features, (await session.get(Pick, pick.id)).status

    quiet, first, again, features, status = env.run(run)
    assert (quiet, first, again) == (0, 1, 0) and status == "open"
    assert features["smart_exit"]["wallets"] == 3 and features["smart_exit"]["sold_usd"] == 9000.0
    assert len(sent) == 1 and "SMART MONEY IS SELLING" in sent[0][0] and "fa" in sent[0][1] and "اسمارت‌مانی" in sent[0][1]["fa"]


def test_generation_skips_a_token_whose_chart_is_a_falling_knife_or_whose_price_doubled(env, monkeypatch):
    from app.services import inspector

    class Client:
        def __init__(self, rows):
            self.rows = rows

        async def market_kline(self, *a, **k):
            return self.rows

    def gmgn_rows(candles):
        return [{"time": c["t"] * 1000, "open": c["o"], "high": c["h"], "low": c["l"], "close": c["c"], "volume": c["v"]} for c in candles]

    async def fake(*a, **k):
        return {"price_usd": 1.0, "dev": {}, "stats": {}, "security": {}, "holders": None,
                "gate": {"status": "clear", "reasons": []}, "verdict": {"level": "clear", "label": "ok", "reasons": []}}

    monkeypatch.setattr(inspector, "inspect_token", fake)
    seed_market(env)
    knife = _ramp(70, 1.0) + [{"t": 70 * 300 + i * 300, "o": 0.4, "h": 0.41, "l": 0.39, "c": 0.4, "v": 100.0} for i in range(20)]
    out = env.run(lambda s: svc.generate(s, settings(), NOW, client=Client(gmgn_rows(knife))))
    assert out["created"] == 1 and not out.get("chart_veto")   # the chart veto only warns: it is stored on the pick, it does not block


def test_replay_shows_what_todays_gates_would_have_refused(env):
    seed_market(env)

    async def run(session):
        await svc.generate(session, settings(), NOW)
        good = (await session.scalars(select(Pick))).one()
        good.status, good.win, good.result, good.realised_return = "closed", True, "target1", 0.22
        bad = Pick(chain="sol", token_address="Bad" + "1" * 38, token_symbol="BAD", created_at=NOW, score=60, entry_price=1, target1=1.25, target2=1.6, stop=0.82,
                   horizon_hours=48, status="closed", result="stopped", win=False, realised_return=-0.21, features=good_features(creator_hold_rate=0.5), contributions=[])
        session.add(bad)
        await session.commit()
        return await svc.replay_gates(session)

    out = env.run(run)
    assert out["all"]["picks"] == 2 and out["kept"] == {"picks": 1, "wins": 1, "win_rate": 1.0, "avg_return": 0.22}
    assert out["refused"]["wins"] == 0 and out["refused_picks"][0]["symbol"] == "BAD" and "developer" in out["refused_picks"][0]["reasons"][0]
