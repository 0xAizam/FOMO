from datetime import UTC, datetime, timedelta

import pytest

from app.analyzers.wallet_pnl import analyze_wallet, build_ledger

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
TOK_A, TOK_B, TOK_C = "TokA", "TokB", "TokC"


def t(hours_ago: float):
    return NOW - timedelta(hours=hours_ago)


def buy(token, qty, usd, hours_ago, fee=0.0, symbol=None):
    return {"side": "buy", "token_address": token, "token_symbol": symbol or token, "token_amount": qty,
            "usd_value": usd, "fee_usd": fee, "price_usd": usd / qty, "traded_at": t(hours_ago)}


def sell(token, qty, usd, hours_ago, fee=0.0, symbol=None):
    return {**buy(token, qty, usd, hours_ago, fee, symbol), "side": "sell"}


def report(trades, **kw):
    return analyze_wallet(trades, now=NOW, **kw)


def win(r, name="all"):
    return r["windows"][name]


def test_simple_round_trip():
    r = report([buy(TOK_A, 100, 100, 10), sell(TOK_A, 100, 150, 5)])
    w = win(r)
    assert w["realized_pnl_usd"] == 50 and w["gross_profit_usd"] == 50 and w["gross_loss_usd"] == 0
    assert w["roi"] == 0.5 and w["trades_won"] == 1 and w["trades_lost"] == 0 and w["win_rate"] == 1.0
    assert w["avg_hold_seconds"] == 5 * 3600
    assert r["open_positions"] == [] and r["unrealized"]["pnl_usd"] == 0.0


def test_partial_sells_use_fifo_lots_exactly():
    # lot1: 100 @ $1.00 (cost 100), lot2: 100 @ $2.00 (cost 200). Sell 150: all of lot1 + half of lot2.
    trades = [buy(TOK_A, 100, 100, 20), buy(TOK_A, 100, 200, 10), sell(TOK_A, 150, 450, 5)]
    r = report(trades)
    w = win(r)
    matched_cost = 100 + 50 * 2.0
    assert w["realized_cost_basis_usd"] == matched_cost
    assert w["realized_pnl_usd"] == 450 - matched_cost == 250
    # 50 tokens remain from lot2 (cost 100)
    (pos,) = r["open_positions"]
    assert pos["qty"] == pytest.approx(50) and pos["cost_usd"] == 100
    # hold time is quantity-weighted: 100 tokens held 15h, 50 tokens held 5h
    assert w["avg_hold_seconds"] == round((100 * 15 + 50 * 5) / 150 * 3600)
    # the second sell closes the position
    r2 = report(trades + [sell(TOK_A, 50, 80, 1)])
    assert win(r2)["realized_pnl_usd"] == 250 + (80 - 100) and r2["open_positions"] == []


def test_fees_reduce_profit_on_both_sides():
    r = report([buy(TOK_A, 100, 100, 10, fee=2.0), sell(TOK_A, 100, 150, 5, fee=3.0)])
    assert win(r)["realized_pnl_usd"] == (150 - 3) - (100 + 2) == 45
    assert win(r)["fees_paid_usd"] == 5.0
    gross = report([buy(TOK_A, 100, 100, 10), sell(TOK_A, 100, 150, 5)])
    assert any("gross of fees" in w for w in win(gross)["warnings"])


def test_a_sell_without_a_recorded_buy_is_not_counted_as_profit():
    r = report([sell(TOK_A, 100, 500, 5)])  # history starts after the real buy
    assert win(r)["realized_pnl_usd"] == 0 and win(r)["trades_won"] == 0
    assert r["coverage"]["unmatched_sells"] == 1 and r["coverage"]["unmatched_usd"] == 500
    assert any("no recorded purchase" in w for w in win(r)["warnings"])
    # a sell larger than the inventory is split: only the matched part counts
    r = report([buy(TOK_A, 100, 100, 10), sell(TOK_A, 200, 400, 5)])
    assert win(r)["realized_pnl_usd"] == 200 - 100 and r["coverage"]["unmatched_usd"] == 200


def test_windows_only_count_events_inside_them_but_use_full_history_for_cost():
    trades = [buy(TOK_A, 100, 100, 24 * 40), sell(TOK_A, 50, 100, 24 * 35),   # 35 days ago: +50
              sell(TOK_A, 50, 30, 2)]                                         # 2 hours ago: -20
    r = report(trades)
    assert win(r, "24h")["realized_pnl_usd"] == -20 and win(r, "24h")["trades_total"] == 1
    assert win(r, "7d")["realized_pnl_usd"] == -20 and win(r, "30d")["realized_pnl_usd"] == -20
    assert win(r, "90d")["realized_pnl_usd"] == 30 and win(r)["realized_pnl_usd"] == 30
    assert win(r, "30d")["realized_cost_basis_usd"] == 50  # basis comes from the old buy


def test_win_loss_counts_and_rates_and_token_level():
    trades = [buy(TOK_A, 10, 10, 50), sell(TOK_A, 10, 20, 40),   # +10
              buy(TOK_B, 10, 10, 50), sell(TOK_B, 10, 5, 40),    # -5
              buy(TOK_C, 10, 10, 50), sell(TOK_C, 5, 10, 40), sell(TOK_C, 5, 3, 39)]  # +5 then -2 => token +3
    w = win(report(trades))
    assert (w["trades_won"], w["trades_lost"]) == (2, 2)  # sells: +10, -5, +5, -2
    assert w["win_rate"] == 0.5 and w["loss_rate"] == 0.5
    assert (w["tokens_closed"], w["tokens_won"], w["tokens_lost"]) == (3, 2, 1) and w["token_win_rate"] == round(2 / 3, 4)
    assert w["best_token"]["token_address"] == TOK_A and w["worst_token"]["token_address"] == TOK_B
    assert w["gross_profit_usd"] == 10 + 5 and w["gross_loss_usd"] == 5 + 2


def test_max_drawdown_of_the_realised_curve():
    # cumulative realised: +100, +150 (peak), +60, +90, +20 (trough) -> max fall = 150 - 20 = 130
    pnls = [100, 50, -90, 30, -70]
    trades = []
    for i, p in enumerate(pnls):
        tok = f"T{i}"
        trades += [buy(tok, 10, 100, 100 - i * 10), sell(tok, 10, 100 + p, 95 - i * 10)]
    w = win(report(trades))
    assert w["max_drawdown_usd"] == 130 and w["max_drawdown_pct_of_peak"] == round(130 / 150, 4)
    assert win(report(trades))["realized_pnl_usd"] == sum(pnls)
    # a wallet that only ever loses has a drawdown in USD but no percentage of a (non-existent) peak
    losing = []
    for i in range(3):
        losing += [buy(f"L{i}", 10, 100, 50 - i * 5), sell(f"L{i}", 10, 80, 48 - i * 5)]
    lw = win(report(losing))
    assert lw["max_drawdown_usd"] == 60 and lw["max_drawdown_pct_of_peak"] is None


def test_unrealized_pnl_is_separate_and_never_guessed():
    trades = [buy(TOK_A, 100, 100, 10), buy(TOK_B, 10, 50, 10)]
    priced = report(trades, prices={TOK_A: 1.5, TOK_B: 3.0})
    assert priced["unrealized"]["pnl_usd"] == (150 - 100) + (30 - 50) and priced["unrealized"]["complete"] is True
    assert win(priced)["realized_pnl_usd"] == 0  # unrealized never leaks into realised
    partial = report(trades, prices={TOK_A: 1.5})
    assert partial["unrealized"]["pnl_usd"] == 50 and partial["unrealized"]["complete"] is False
    assert partial["unrealized"]["unpriced_cost_usd"] == 50
    none = report(trades)
    assert none["unrealized"]["pnl_usd"] is None and none["unrealized"]["open_cost_usd"] == 150


def test_reliability_and_assessment_never_use_volume():
    big_volume_few_trades = report([buy(TOK_A, 1, 1_000_000, 10), sell(TOK_A, 1, 2_000_000, 5)])
    w = win(big_volume_few_trades)
    assert w["reliability"] == "insufficient" and w["assessment"] == "insufficient_data"
    assert any("need 5 sells" in x for x in w["warnings"])

    trades = []
    for i in range(6):
        trades += [buy(f"W{i}", 10, 10, 100 - i * 10), sell(f"W{i}", 10, 13, 95 - i * 10)]
    partial = win(report(trades))  # enough trades, but history_complete is unknown
    assert partial["reliability"] == "partial" and partial["assessment"] == "profitable"
    complete = win(report(trades, history_complete=True))
    assert complete["reliability"] == "complete"
    losers = []
    for i in range(6):
        losers += [buy(f"X{i}", 10, 10, 100 - i * 10), sell(f"X{i}", 10, 7, 95 - i * 10)]
    assert win(report(losers, history_complete=True))["assessment"] == "unprofitable"
    mixed = trades + [buy("Z", 10, 100, 3), sell("Z", 10, 100, 2)]
    assert win(report(mixed, history_complete=True))["assessment"] == "profitable"  # flat extra trade changes nothing


def test_activity_counts_per_window_and_averages():
    trades = [buy(TOK_A, 10, 100, 1), buy(TOK_B, 10, 300, 24 * 3), sell(TOK_B, 10, 300, 24 * 3 - 1),
              buy(TOK_C, 10, 200, 24 * 20)]
    r = report(trades)
    assert [win(r, k)["trades_total"] for k in ("24h", "7d", "30d", "90d", "all")] == [1, 3, 4, 4, 4]
    assert win(r)["avg_buy_size_usd"] == 200 and win(r)["avg_sell_size_usd"] == 300


def test_token_breakdown_average_prices_and_status():
    trades = [buy(TOK_A, 100, 100, 10), buy(TOK_A, 100, 300, 9), sell(TOK_A, 100, 400, 5), buy(TOK_B, 10, 10, 4)]
    rows = {row["token_address"]: row for row in report(trades)["tokens"]}
    a = rows[TOK_A]
    assert a["avg_entry_price"] == 2.0 and a["avg_exit_price"] == 4.0 and a["status"] == "partial"
    assert rows[TOK_B]["status"] == "open" and rows[TOK_B]["avg_exit_price"] is None


def test_bad_rows_transfers_and_ordering():
    trades = [
        {"side": "buy", "token_address": TOK_A, "token_amount": None, "usd_value": 50, "price_usd": 0.5, "traded_at": t(10)},  # qty from usd/price
        {"side": "transfer_in", "token_address": TOK_A, "token_amount": 5, "usd_value": 0, "traded_at": t(9)},
        {"side": "buy", "token_address": TOK_A, "token_amount": -5, "usd_value": 10, "traded_at": t(8)},   # invalid
        {"side": "swap", "token_address": TOK_A, "token_amount": 1, "usd_value": 1, "traded_at": t(7)},    # unknown side
        sell(TOK_A, 100, 75, 6),                                                                           # listed AFTER in time order
    ]
    ledger = build_ledger(list(reversed(trades)))  # input order must not matter
    assert ledger.invalid == 2 and ledger.ignored_transfers == 1
    r = report(list(reversed(trades)))
    assert win(r)["realized_pnl_usd"] == 25 and r["coverage"]["invalid_trades"] == 2


def test_empty_wallet_is_safe():
    r = report([])
    assert win(r)["realized_pnl_usd"] == 0 and win(r)["win_rate"] is None and win(r)["reliability"] == "insufficient"
    assert r["curve"] == [] and r["coverage"]["trades_used"] == 0
    assert r["unrealized"]["pnl_usd"] == 0.0


def test_curve_is_downsampled_and_ordered():
    trades = []
    for i in range(500):
        trades += [buy(f"C{i}", 1, 1, 1000 - i), sell(f"C{i}", 1, 2, 999.5 - i)]
    curve = report(trades)["curve"]
    assert len(curve) <= 201 and curve == sorted(curve, key=lambda p: p["t"]) and curve[-1]["pnl"] == 500
