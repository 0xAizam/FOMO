from datetime import UTC, datetime, timedelta

from app.analyzers.backtest import evaluate_points, price_outcome, replay, summarize

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
END = T0 + timedelta(days=3)


def buy(wallet, minutes, usd=600.0, token="TOK", price=1.0, side="buy"):
    return {"wallet": wallet, "side": side, "amount_usd": usd, "traded_at": T0 + timedelta(minutes=minutes), "chain": "sol",
            "token_symbol": token, "price_usd": price, "is_open_or_close": 0}


def hours(h, minutes=0):
    return (T0 + timedelta(hours=h, minutes=minutes)).timestamp()


def three_buyers(token="TOK"):
    return {token: [buy("A", 0, token=token), buy("B", 10, token=token), buy("C", 20, token=token)]}


def test_signal_fires_only_when_enough_independent_buyers_have_bought_so_far():
    signals, baseline = replay(three_buyers(), T0, END)
    assert len(signals) == 1 and signals[0]["at"] == T0 + timedelta(minutes=20) and signals[0]["independent"] == 3
    assert len(baseline) == 1 and baseline[0]["at"] == T0  # the 1-buyer point; the 2-buyer one is inside the cooldown


def test_future_trades_do_not_change_an_earlier_signal():
    base, _ = replay(three_buyers(), T0, END)
    more = three_buyers()
    more["TOK"] += [buy(w, 30 + i, 5000.0) for i, w in enumerate("DEFGH")]
    later, _ = replay(more, T0, T0 + timedelta(minutes=20))  # replay stops at the signal time
    assert later[0]["score"] == base[0]["score"] and later[0]["independent"] == 3


def test_cooldown_blocks_repeat_signals_per_token():
    rows = three_buyers()["TOK"] + [buy("D", 60), buy("E", 70)]
    signals, _ = replay({"TOK": rows}, T0, END, cooldown_hours=6)
    assert len(signals) == 1
    signals, _ = replay({"TOK": rows}, T0, END, cooldown_hours=0)
    assert len(signals) >= 2


def test_weights_known_at_the_time_are_used():
    rows = three_buyers()
    heavy, _ = replay(rows, T0, END, weights_fn=lambda w, at: 1.5)
    light, _ = replay(rows, T0, END, weights_fn=lambda w, at: 0.5)
    assert heavy[0]["score"] > light[0]["score"]
    seen = []
    replay(rows, T0, END, weights_fn=lambda w, at: seen.append(at))
    assert max(seen) <= T0 + timedelta(minutes=20)


def test_entry_waits_for_the_delay_and_horizons_never_use_unmatured_or_future_prices():
    series = [(hours(0, 20), 1.0), (hours(0, 25), 1.0), (hours(1, 25), 1.5), (hours(24, 25), 2.0), (hours(80), 50.0)]
    out = price_outcome(hours(0, 20), series, end_ts=END.timestamp(), entry_delay=300)
    assert out["entry_price"] == 1.0 and out["entry_ts"] == hours(0, 25)
    assert out["price_1h"] == 1.5 and out["price_6h"] is None and out["price_24h"] == 2.0
    assert out["max_price_after"] == 2.0  # the 50x print 80 hours later is beyond the 24h window and `end`
    early_end = price_outcome(hours(0, 20), series, end_ts=hours(5), entry_delay=300)
    assert early_end["price_1h"] == 1.5 and early_end["price_24h"] is None  # not matured at the replay end
    assert early_end["max_price_after"] == 1.5


def test_no_price_after_the_signal_means_nodata_not_an_invented_price():
    only_before = price_outcome(hours(0, 20), [(hours(0, 10), 1.0)], END.timestamp())
    assert only_before["entry_price"] is None
    far = price_outcome(hours(0, 20), [(hours(5), 1.0)], END.timestamp())  # first price is 4.5h later: too stale
    assert far["entry_price"] is None


def test_costs_baseline_survivorship_and_summary():
    # token WIN rises, token DEAD never prints another price (it died): it must stay in the statistics as nodata
    trades = {**three_buyers("WIN"), **three_buyers("DEAD")}
    series = {"WIN": [(hours(0, 25), 1.0), (hours(1, 25), 1.5), (hours(24, 25), 2.0)], "DEAD": [(hours(0, 5), 1.0)]}
    signals, baseline = replay(trades, T0, END)
    ev = evaluate_points(signals, series, END, entry_delay=300, cost_pct=3.0)
    by = {s["token"]: s for s in ev}
    assert round(by["WIN"]["ret_1h"], 4) == 0.47 and round(by["WIN"]["ret_24h"], 4) == 0.97
    assert by["DEAD"]["ret_1h"] is None and by["DEAD"]["entry_price"] is None
    summary = summarize(ev, evaluate_points(baseline, series, END, 300, 3.0))
    h1 = summary["by_horizon"]["1h"]
    assert h1["signals"] == 2 and h1["evaluated"] == 1 and h1["nodata"] == 1 and h1["win_rate"] == 1.0
    assert h1["win_rate_floor"] == 0.5 and h1["nodata_share"] == 0.5     # survivorship bound
    assert summary["by_level"]["strong"]["24h"]["evaluated"] == 1
    assert summary["lift_vs_baseline"]["1h"] is None or isinstance(summary["lift_vs_baseline"]["1h"], float)
    assert summary["baseline"]["1h"]["signals"] == 2


def test_losing_signals_are_counted_as_losses():
    trades = three_buyers("RUG")
    series = {"RUG": [(hours(0, 25), 1.0), (hours(1, 25), 0.4), (hours(24, 25), 0.01)]}
    signals, _ = replay(trades, T0, END)
    ev = evaluate_points(signals, series, END, 300, 3.0)
    assert ev[0]["ret_1h"] < -0.5 and ev[0]["max_drawdown"] <= -0.59
    stats = summarize(ev, [])["by_horizon"]["24h"]
    assert stats["win_rate"] == 0.0 and stats["worst"] < -0.9
