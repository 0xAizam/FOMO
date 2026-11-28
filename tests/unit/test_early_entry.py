from app.analyzers.early_entry import (
    HORIZONS,
    entry_score,
    evaluate_exit,
    evaluate_outcome,
    is_early,
    wallet_early_score,
)

RES = 300
T0 = 1_700_000_000  # entry time


def candle(open_t, o, h, low, c):
    return {"t": open_t, "o": o, "h": h, "l": low, "c": c, "v": 1.0}


def flat_candles(start, end, price, res=RES):
    return [candle(t, price, price, price, price) for t in range(start, end, res)]


def ramp(start, hours, p0, p1, res=RES):
    n = int(hours * 3600 / res)
    out = []
    for i in range(n):
        a = p0 + (p1 - p0) * i / n
        b = p0 + (p1 - p0) * (i + 1) / n
        out.append(candle(start + i * res, a, max(a, b), min(a, b), b))
    return out


def test_early_requires_a_known_creation_time_and_the_window():
    assert is_early(T0 - 600, T0) and is_early(T0 - 86_400, T0)
    assert not is_early(T0 - 86_401, T0) and not is_early(None, T0)
    assert not is_early(T0 + 10, T0)  # buy "before" the token existed: bad data, not early


def test_horizon_prices_use_only_matured_horizons_and_candles_after_entry():
    entry = T0 + 123  # not on a candle boundary
    candles = ramp(T0 - 3600, 30, 1.0, 4.0)  # starts BEFORE the entry
    out = evaluate_outcome(entry, 1.0, candles, now=entry + 7 * 3600, resolution=RES)
    assert out["price_1h"] is not None and out["price_6h"] is not None
    assert out["price_24h"] is None and out["status"] == "partial"  # 24h not matured at +7h
    assert out["evaluated_through"] <= entry + 7 * 3600
    # the candle that straddles the entry is ignored (it contains pre-entry prices)
    assert all(c["t"] >= entry for c in candles if c["t"] + RES <= out["evaluated_through"] and c["t"] >= entry)
    assert out["max_price_after"] <= max(c["h"] for c in candles if c["t"] >= entry and c["t"] + RES <= entry + 7 * 3600)


def test_no_look_ahead_future_candles_change_nothing():
    entry = T0
    now = entry + 8 * 3600
    past = ramp(entry, 8, 1.0, 2.0)
    clean = evaluate_outcome(entry, 1.0, past, now, RES)
    poisoned = past + ramp(now, 20, 50.0, 0.0001)  # wild prices AFTER "now"
    assert evaluate_outcome(entry, 1.0, poisoned, now, RES) == clean
    # candles still open at `now` are not used either
    open_candle = [candle(now - RES // 2, 1.0, 999.0, 0.0001, 5.0)]
    assert evaluate_outcome(entry, 1.0, past + open_candle, now, RES) == clean


def test_horizon_without_data_stays_unknown_instead_of_being_filled_in():
    entry = T0
    sparse = ramp(entry, 2, 1.0, 1.2)  # data stops after 2 hours
    out = evaluate_outcome(entry, 1.0, sparse, now=entry + 30 * 3600, resolution=RES)
    assert out["price_1h"] is not None
    assert out["price_6h"] is None and out["price_24h"] is None  # matured in time, but no data reaches it
    assert evaluate_outcome(entry, 1.0, [], entry + 99999, RES)["status"] == "pending"
    assert evaluate_outcome(entry, 0.0, sparse, entry + 99999, RES)["status"] == "pending"


def test_complete_status_and_extremes():
    entry = T0
    candles = ramp(entry, 12, 1.0, 3.0) + ramp(entry + 12 * 3600, 13, 3.0, 0.6)
    out = evaluate_outcome(entry, 1.0, candles, entry + 26 * 3600, RES)
    assert out["status"] == "complete"
    assert out["max_price_after"] >= 3.0 and out["min_price_after"] <= 1.0 or out["min_price_after"] >= 0.6
    assert out["price_24h"] is not None and out["price_24h"] < out["price_6h"]


def outcome(p1=None, p6=None, p24=None, mx=None, mn=None):
    return {"price_1h": p1, "price_6h": p6, "price_24h": p24, "max_price_after": mx, "min_price_after": mn}


def test_score_is_none_until_a_horizon_matures():
    assert entry_score(60, 1.0, outcome()) is None
    assert entry_score(60, 1.0, outcome(mx=5.0, mn=0.9)) is None  # a peak alone is not a matured result


def test_score_rewards_early_and_profitable_and_punishes_deep_drawdowns():
    great = entry_score(30, 1.0, outcome(2.0, 3.0, 3.5, 4.0, 0.95))
    late = entry_score(5 * 3600, 1.0, outcome(2.0, 3.0, 3.5, 4.0, 0.95))
    loser = entry_score(30, 1.0, outcome(0.7, 0.5, 0.3, 1.05, 0.25))
    assert great > late > loser and 0 <= loser <= great <= 100
    deep = entry_score(30, 1.0, outcome(1.5, 1.5, 1.5, 1.6, 0.2))
    shallow = entry_score(30, 1.0, outcome(1.5, 1.5, 1.5, 1.6, 0.95))
    assert shallow > deep
    assert entry_score(30, 1.0, outcome(1.5, mx=1.6, mn=0.95)) is not None  # one matured horizon is enough


def test_wallet_score_needs_samples_shrinks_and_respects_as_of():
    def entry(score, at, delay=60, p=1.0, p24=2.0, mx=2.5):
        return {"score": score, "event_at": at, "delay_seconds": delay, "price_usd": p, "price_24h": p24,
                "price_1h": None, "price_6h": None, "max_price_after": mx}

    assert wallet_early_score([entry(90, 1), entry(90, 2)])["score"] is None
    three = wallet_early_score([entry(90, 1), entry(90, 2), entry(90, 3)])
    assert 50 < three["score"] < 90 and three["entries_scored"] == 3  # pulled toward 50
    ten = wallet_early_score([entry(90, i) for i in range(10)])
    assert ten["score"] > three["score"] and ten["confidence"] == 1.0 and ten["hit_rate"] == 1.0
    assert ten["median_delay_seconds"] == 60
    later = [entry(90, 1), entry(90, 2), entry(90, 3), entry(10, 100), entry(10, 101)]
    assert wallet_early_score(later, as_of=3)["entries_scored"] == 3  # later entries are invisible as of t=3
    assert wallet_early_score(later)["entries_scored"] == 5
    unscored = wallet_early_score([entry(None, 1)] * 5)
    assert unscored["score"] is None and "at least 3" in unscored["note"]


def test_exit_before_a_dump_and_exit_that_missed_a_rally():
    ts = T0
    dump = ramp(ts, 6, 2.0, 0.8)
    out = evaluate_exit(ts, 2.0, dump, ts + 7 * 3600, RES)
    assert out["label"] == "exited_before_dump" and out["drop_after_pct"] <= -0.3 and out["score"] >= 80
    rally = ramp(ts, 6, 2.0, 4.0)
    early = evaluate_exit(ts, 2.0, rally, ts + 7 * 3600, RES)
    assert early["label"] == "exited_early_missed_gain" and early["score"] < 60
    quiet = evaluate_exit(ts, 2.0, flat_candles(ts, ts + 6 * 3600, 2.0), ts + 7 * 3600, RES)
    assert quiet["label"] == "neutral"
    assert evaluate_exit(ts, 2.0, [], ts + 7 * 3600, RES)["label"] == "unknown"


def test_exit_uses_no_future_data():
    ts, now = T0, T0 + 2 * 3600
    seen = evaluate_exit(ts, 2.0, flat_candles(ts, now, 2.0), now, RES)
    poisoned = evaluate_exit(ts, 2.0, flat_candles(ts, now, 2.0) + ramp(now, 10, 2.0, 0.01), now, RES)
    assert seen == poisoned and seen["label"] == "neutral"


def test_horizons_constant_is_the_requested_ones():
    assert HORIZONS == {"15m": 900, "1h": 3600, "6h": 21600, "24h": 86400}
