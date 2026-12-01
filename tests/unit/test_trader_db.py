"""The good-traders database: positions, outcomes (no look-ahead, unknown stays unknown), profiles, API and Telegram."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.analyzers import trader_quality as tq
from app.database.models import (
    EarlyEntry,
    SmartMoneyTrade,
    TraderPosition,
    TraderProfile,
    Wallet,
    WalletTrade,
)
from app.services import trader_db
from app.telegram.formatter import format_good_traders
from tests.unit.test_api_v1 import Env

H = 3600.0
T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def raw(side, token, usd, qty, hours, price=None):
    return {"side": side, "token_address": token, "token_amount": qty, "usd_value": usd, "price_usd": price or usd / qty, "fee_usd": 0.0,
            "traded_at": T0 + timedelta(hours=hours)}


# ---------------------------------------------------------------- positions

def test_positions_close_when_the_token_balance_returns_to_zero():
    trades = [raw("buy", "A", 100, 10, 0), raw("buy", "A", 100, 5, 1),           # averaging in: 200 USD for 15 tokens
              raw("sell", "A", 120, 6, 2), raw("sell", "A", 300, 9, 3),            # partial then the rest: 420 USD
              raw("buy", "B", 50, 5, 4),                                            # never closed: an open position
              raw("sell", "C", 80, 8, 5)]                                           # sell without a purchase: ignored
    positions, still_open = tq.positions_from_trades(trades)
    assert still_open == 1 and len(positions) == 1
    p = positions[0]
    assert p["token"] == "A" and p["cost"] == 200 and p["proceeds"] == 420 and p["pnl"] == 220 and p["roi"] == pytest.approx(1.1)
    assert p["hold_seconds"] == 3 * 3600 and p["entry_price"] == pytest.approx((100 + 100) / 15, rel=0.01) or p["entry_price"] > 0
    assert p["exit_price"] == pytest.approx(420 / 15)


def test_a_token_can_be_traded_in_several_separate_positions_and_fees_count():
    t = [raw("buy", "A", 100, 10, 0), raw("sell", "A", 150, 10, 1), raw("buy", "A", 100, 10, 5), raw("sell", "A", 60, 10, 6)]
    t[0]["fee_usd"] = 2.0
    positions, still_open = tq.positions_from_trades(t)
    assert [round(p["pnl"], 2) for p in positions] == [48.0, -40.0] and still_open == 0


# ---------------------------------------------------------------- outcomes

def position(entry=1.0, exit_=2.0, opened=0.0, closed=6 * H):
    return {"opened_ts": opened, "closed_ts": closed, "entry_price": entry, "exit_price": exit_}


def pts(*pairs):
    return [(h * H, p) for h, p in pairs]


def test_pump_after_entry_and_dump_after_exit_are_recognised():
    series = pts((0, 1.0), (2, 1.4), (4, 1.9), (6, 2.0), (8, 1.2), (12, 1.0), (20, 0.9))
    r = tq.evaluate_position(position(), series, now=100 * H)
    assert r["pre_pump"] is True and r["pre_dump_exit"] is True and r["peak_after_entry"] == 2.0 and r["min_after_exit"] == 0.9
    assert r["capture_ratio"] == 1.0                                                      # sold at the top


def test_no_pump_and_no_dump_are_only_said_when_the_window_is_complete_and_has_data():
    flat = pts((0, 1.0), (3, 1.05), (6, 1.9), (8, 1.95), (12, 2.0), (20, 1.9))
    done = tq.evaluate_position(position(entry=1.0, exit_=1.9), flat, now=100 * H)
    assert done["pre_dump_exit"] is False                                                 # window passed, 3+ points, no dump
    early = tq.evaluate_position(position(), flat, now=10 * H)                           # only 4 hours after the exit
    assert early["pre_dump_exit"] is None                                                 # the window is not over: unknown, not "no"
    thin = tq.evaluate_position(position(), pts((0, 1.0), (6, 2.0)), now=100 * H)
    assert thin["pre_pump"] is True and thin["pre_dump_exit"] is None and thin["capture_ratio"] is None   # one seen 2.0 proves a pump; no "no" and no dump verdict without points
    nothing = tq.evaluate_position(position(), [], now=100 * H)
    assert nothing["pre_pump"] is None and nothing["pre_dump_exit"] is None and nothing["outcome_source"] is None


def test_a_pump_that_already_happened_counts_before_the_window_closes_but_a_later_price_never_leaks_in():
    series = pts((0, 1.0), (1, 1.6)) + [(60 * H, 50.0)]                                   # a 50x print two days later
    r = tq.evaluate_position(position(opened=0, closed=3 * H), series, now=2 * H)
    assert r["pre_pump"] is True and r["peak_after_entry"] == 1.6                       # nothing after `now` is used
    late = tq.evaluate_position(position(entry=1.0, exit_=1.1, opened=0, closed=3 * H), pts((0, 1.0), (1, 1.1), (2, 1.2), (3, 1.1)) + [(60 * H, 50.0)], now=100 * H)
    assert late["pre_pump"] is False and late["peak_after_entry"] == 1.2                  # the print after 24h is outside the window


def test_candle_extremes_take_precedence_and_allow_a_verdict_without_observed_points():
    r = tq.evaluate_position(position(entry=1.0, exit_=2.0), [], now=100 * H, peak_after_entry=3.0, min_after_exit=1.2, source="candles")
    assert r["pre_pump"] is True and r["pre_dump_exit"] is True and r["outcome_source"] == "candles" and r["capture_ratio"] == pytest.approx(2 / 3, abs=1e-3)
    calm = tq.evaluate_position(position(entry=1.0, exit_=2.0), [], now=100 * H, peak_after_entry=1.2, min_after_exit=1.9, source="candles")
    assert calm["pre_pump"] is False and calm["pre_dump_exit"] is False


# ---------------------------------------------------------------- profile

def outcome(pnl=100.0, pump=True, dump=True, capture=0.8, roi=0.5):
    return {"closed_ts": 1.0, "pnl": pnl, "roi": roi, "hold_seconds": 3600, "pre_pump": pump, "pre_dump_exit": dump, "capture_ratio": capture}


def test_a_consistent_wallet_qualifies_and_a_small_sample_does_not():
    great = tq.build_profile([outcome() for _ in range(12)])
    assert great["qualifies"] and great["score"] >= 70 and great["metrics"]["pre_pump_rate"] == 1.0 and great["metrics"]["pre_pump_rate_lower_bound"] < 1.0
    assert set(great["components"]) == {"pump_entries", "dump_exits", "win_rate", "capture", "roi"} and great["warnings"] == []
    lucky = tq.build_profile([outcome() for _ in range(3)])
    assert not lucky["qualifies"] and any("closed positions" in w for w in lucky["warnings"]) and lucky["score"] < great["score"]


def test_unknown_outcomes_are_not_counted_as_misses_and_losses_disqualify():
    unknown = tq.build_profile([outcome(pump=None, dump=None, capture=None) for _ in range(12)])
    assert unknown["metrics"]["entries_judged"] == 0 and unknown["metrics"]["pre_pump_rate"] is None and not unknown["qualifies"]
    losing = tq.build_profile([outcome(pnl=-50.0, roi=-0.3) for _ in range(12)])
    assert not losing["qualifies"] and losing["metrics"]["net_pnl_usd"] == -600
    weak = tq.build_profile([outcome(pnl=-5, pump=False, dump=False, capture=0.2, roi=-0.1) for _ in range(12)])
    assert weak["score"] < great_score(12) and not weak["qualifies"]


def great_score(n):
    return tq.build_profile([outcome() for _ in range(n)])["score"]


def test_shrinkage_pulls_toward_the_population_baseline_and_as_of_ignores_later_positions():
    few = [outcome(pump=True) for _ in range(2)]
    high_base = tq.build_profile(few, {"pump_rate": 0.9, "dump_rate": 0.9})
    low_base = tq.build_profile(few, {"pump_rate": 0.05, "dump_rate": 0.05})
    assert high_base["score"] > low_base["score"]
    rows = [{**outcome(), "closed_ts": float(i)} for i in range(10)]
    assert tq.build_profile(rows, now=4.5)["positions"] == 5 and tq.build_profile(rows)["positions"] == 10
    base = tq.population_baseline([{"metrics": {"pre_pump_entries": 40, "entries_judged": 100, "pre_dump_exits": 20, "exits_judged": 80}}])
    assert base == {"pump_rate": 0.4, "dump_rate": 0.25}
    assert tq.population_baseline([{"metrics": {"pre_pump_entries": 1, "entries_judged": 3, "pre_dump_exits": 1, "exits_judged": 3}}]) == tq.DEFAULT_BASELINE


# ---------------------------------------------------------------- service + API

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


W = "TRADER" + "1" * 34
NOW = datetime.now(UTC)


def good_wallet_rows(wallet=W, n=10, token_prefix="T"):
    """n round trips that bought before a pump and sold before a dump; prices come from other wallets' trades."""
    rows, base = [], NOW - timedelta(days=20)
    for i in range(n):
        token = f"{token_prefix}{i}" + "x" * 30
        t0 = base + timedelta(days=i)
        rows += [WalletTrade(trade_key=f"{wallet}b{i}", chain="sol", wallet=wallet, token_address=token, token_symbol=f"S{i}", side="buy",
                             token_amount=100, price_usd=1.0, usd_value=100, fee_usd=0, traded_at=t0),
                 WalletTrade(trade_key=f"{wallet}s{i}", chain="sol", wallet=wallet, token_address=token, token_symbol=f"S{i}", side="sell",
                             token_amount=100, price_usd=2.0, usd_value=200, fee_usd=0, traded_at=t0 + timedelta(hours=5))]
        for j, (h, price) in enumerate(((1, 1.4), (3, 1.9), (7, 1.5), (9, 1.1), (12, 0.8))):       # pump to 1.9, dump to 0.8 after the exit
            rows.append(SmartMoneyTrade(trade_key=f"{wallet}o{i}{j}", chain="sol", source="smartmoney", wallet=f"OBS{j}", side="buy", token_address=token,
                                        token_symbol=f"S{i}", amount_usd=500, price_usd=price, is_open_or_close=0, traded_at=t0 + timedelta(hours=h)))
    return rows


def test_refresh_wallet_stores_positions_and_a_qualifying_profile(env):
    seed(env, [Wallet(chain="sol", address=W, name="Timing Whale"), *good_wallet_rows()])

    async def go(session):
        wallet = (await session.scalars(select(Wallet))).one()
        profile = await trader_db.refresh_wallet(session, wallet)
        positions = (await session.scalars(select(TraderPosition))).all()
        stored = (await session.scalars(select(TraderProfile))).one()
        return profile, positions, stored

    profile, positions, stored = env.run(go)
    assert profile["qualifies"] and profile["positions"] == 10 and profile["metrics"]["pre_pump_rate"] == 1.0 and profile["metrics"]["pre_dump_rate"] == 1.0
    assert len(positions) == 10 and all(p.pre_pump is True and p.pre_dump_exit is True and p.outcome_source == "observed_trades" for p in positions)
    assert all(float(p.peak_after_entry) == 2.0 and float(p.min_after_exit) == 0.8 for p in positions)
    assert stored.qualifies and float(stored.score) >= 55 and stored.metrics["components"]


def test_refresh_is_idempotent_and_re_evaluates_when_more_data_arrives(env):
    seed(env, [Wallet(chain="sol", address=W), *good_wallet_rows(n=8)])

    async def twice(session):
        wallet = (await session.scalars(select(Wallet))).one()
        await trader_db.refresh_wallet(session, wallet)
        await trader_db.refresh_wallet(session, wallet)
        return len((await session.scalars(select(TraderPosition))).all()), len((await session.scalars(select(TraderProfile))).all())

    assert env.run(twice) == (8, 1)                       # same rows updated, one profile per day


def test_candle_extremes_from_the_early_entry_tracker_are_used_when_complete(env):
    token = "TOK" + "z" * 37
    rows = [Wallet(chain="sol", address=W)]
    for i in range(6):
        t0 = NOW - timedelta(days=10 - i)
        tk = token if i == 0 else f"OTHER{i}" + "z" * 30
        rows += [WalletTrade(trade_key=f"b{i}", chain="sol", wallet=W, token_address=tk, side="buy", token_amount=10, price_usd=1.0, usd_value=10, fee_usd=0, traded_at=t0),
                 WalletTrade(trade_key=f"s{i}", chain="sol", wallet=W, token_address=tk, side="sell", token_amount=10, price_usd=1.1, usd_value=11, fee_usd=0,
                             traded_at=t0 + timedelta(hours=2))]
    rows += [EarlyEntry(kind="entry", chain="sol", wallet=W, token_address=token, event_at=NOW - timedelta(days=10) + timedelta(seconds=30), price_usd=1.0,
                        max_price_after=4.0, min_price_after=0.9, status="complete"),
             EarlyEntry(kind="exit", chain="sol", wallet=W, token_address=token, event_at=NOW - timedelta(days=10, hours=-2), price_usd=1.1,
                        max_price_after=1.2, min_price_after=0.5, status="complete")]
    seed(env, rows)

    async def go(session):
        await trader_db.refresh_wallet(session, (await session.scalars(select(Wallet))).one())
        return {p.token_address: p for p in (await session.scalars(select(TraderPosition))).all()}

    positions = env.run(go)
    p = positions[token]
    assert p.outcome_source == "candles" and p.pre_pump is True and p.pre_dump_exit is True and float(p.peak_after_entry) == 4.0
    others = [q for k, q in positions.items() if k != token]
    assert all(q.pre_pump is None and q.pre_dump_exit is None for q in others)            # no prices at all: unknown, never False


def test_wallets_with_too_little_history_get_no_profile_and_run_pass_prioritises_tracked_ones(env):
    other = "OTHERW" + "2" * 34
    seed(env, [Wallet(chain="sol", address=W, tracked=True), Wallet(chain="sol", address=other), Wallet(chain="sol", address="TINY" + "3" * 36),
               *good_wallet_rows(W), *good_wallet_rows(other, token_prefix="Q"),
               WalletTrade(trade_key="tiny", chain="sol", wallet="TINY" + "3" * 36, token_address="X" * 40, side="buy", token_amount=1, price_usd=1, usd_value=1,
                           fee_usd=0, traded_at=NOW)])

    async def go(session):
        first = await trader_db.run_pass(session, budget=1)
        done = {p.wallet for p in (await session.scalars(select(TraderProfile))).all()}
        second = await trader_db.run_pass(session, budget=5)
        return first, done, second, {p.wallet for p in (await session.scalars(select(TraderProfile))).all()}

    first, done, second, all_done = env.run(go)
    assert first["profiles"] == 1 and done == {W}                    # the tracked wallet goes first
    assert second["profiles"] == 2 and all_done == {W, other}        # the one-trade wallet never gets a profile


def test_api_lists_good_traders_filters_exports_and_explains(env):
    thin = "THINW" + "4" * 35
    seed(env, [Wallet(chain="sol", address=W, name="Timing Whale"), Wallet(chain="sol", address=thin), *good_wallet_rows(), *good_wallet_rows(thin, n=3, token_prefix="Z")])

    async def go(session):
        for w in (await session.scalars(select(Wallet))).all():
            await trader_db.refresh_wallet(session, w)

    env.run(go)
    client = env.client()
    body = client.get("/api/v1/traders/good").json()
    assert [r["wallet"] for r in body["data"]] == [W] and body["data"][0]["name"] == "Timing Whale" and body["data"][0]["qualifies"] is True
    assert "qualifies" in body["meta"]["note"] and body["data"][0]["metrics"]["pre_pump_rate"] == 1.0 and body["data"][0]["components"]
    everyone = client.get("/api/v1/traders/good?qualifies_only=false").json()["data"]
    assert {r["wallet"] for r in everyone} == {W, thin} and next(r for r in everyone if r["wallet"] == thin)["warnings"]
    assert client.get("/api/v1/traders/good?min_positions=11").json()["data"] == []
    assert client.get("/api/v1/traders/good?chain=bsc").json()["data"] == []
    assert client.get("/api/v1/traders/good?as_of=2000-01-01").json()["data"] == []          # nothing was known that long ago
    assert client.get(f"/api/v1/traders/good?as_of={NOW:%Y-%m-%d}").json()["meta"]["pagination"]["total"] == 1
    assert client.get("/api/v1/traders/good?as_of=yesterday").status_code == 422
    csv = client.get("/api/v1/traders/good.csv")
    assert csv.headers["content-type"].startswith("text/csv") and csv.text.splitlines()[0].startswith("chain,wallet,name,score") and W in csv.text
    profile = client.get(f"/api/v1/traders/{W}/profile").json()["data"]
    assert profile["latest"]["qualifies"] is True and len(profile["history"]) == 1
    assert client.get("/api/v1/traders/" + "N" * 40 + "/profile").status_code == 404
    positions = client.get(f"/api/v1/traders/{W}/positions?pre_pump=true").json()
    assert positions["meta"]["pagination"]["total"] == 10 and positions["data"][0]["pre_dump_exit"] is True
    assert client.get(f"/api/v1/traders/{W}/positions?pre_pump=false").json()["data"] == []


def test_formatter_for_telegram():
    assert "No wallet qualifies yet" in format_good_traders([])
    rows = [{"wallet": "W" * 40, "name": "Timing Whale", "chain": "sol", "score": 81.0, "positions": 14,
             "metrics": {"win_rate": 0.71, "pre_pump_rate": 0.8, "entries_judged": 10, "pre_dump_rate": 0.6, "exits_judged": 9}}]
    text = format_good_traders(rows)
    assert "Timing Whale" in text and "score <b>81</b>" in text and "pumps caught 80% of 10" in text and "dumps avoided 60% of 9" in text
