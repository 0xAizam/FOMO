from datetime import UTC, datetime, timedelta

import pytest

from app.services.smart_timeline import WINDOWS, build_timeline

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def trade(wallet, side, usd, minutes_ago, full_close=None):
    return {"wallet": wallet, "side": side, "amount_usd": usd, "traded_at": NOW - timedelta(minutes=minutes_ago),
            "is_open_or_close": full_close}


def test_windows_cover_the_requested_ranges():
    assert set(WINDOWS) == {"1h", "6h", "24h", "7d", "30d"}
    for minutes, bucket in WINDOWS.values():
        assert minutes % bucket == 0


def test_buckets_totals_and_pressure():
    trades = [trade("w1", "buy", 100, 5), trade("w2", "buy", 300, 8), trade("w3", "sell", 100, 50, full_close=1)]
    t = build_timeline(trades, "1h", NOW)
    assert len(t["buckets"]) == 12 and t["bucket_minutes"] == 5
    s = t["summary"]
    assert (s["unique_buyers"], s["unique_sellers"]) == (2, 1)
    assert s["buy_usd"] == 400 and s["sell_usd"] == 100 and s["net_inflow_usd"] == 300
    assert s["net_pressure"] == pytest.approx(300 / 500)
    assert sum(b["buys"] for b in t["buckets"]) == 2 and sum(b["sells"] for b in t["buckets"]) == 1
    assert t["buckets"][-2]["buy_usd"] == 100 or t["buckets"][-1]["buy_usd"] == 100  # the newest bucket holds the 5-minute-old buy


def test_new_entrants_are_wallets_whose_first_stored_buy_falls_in_the_window():
    trades = [trade("old", "buy", 50, 60 * 24 * 3), trade("old", "buy", 50, 10),   # first buy 3 days ago: not new
              trade("fresh", "buy", 80, 20)]                                       # first buy inside the window
    t = build_timeline(trades, "1h", NOW)
    assert t["new_entrants"] == ["fresh"] and t["summary"]["new_entrants"] == 1
    wide = build_timeline(trades, "7d", NOW)
    assert wide["new_entrants"] == ["fresh", "old"]
    assert wide["history_starts_at"] == NOW - timedelta(days=3)


def test_exits_use_the_providers_full_close_flag():
    trades = [trade("a", "buy", 100, 40), trade("a", "sell", 50, 30, full_close=0), trade("b", "buy", 100, 40),
              trade("b", "sell", 100, 20, full_close=1)]
    t = build_timeline(trades, "1h", NOW)
    assert t["exited_wallets"] == ["b"] and t["summary"]["exits"] == 1 and t["summary"]["unique_sellers"] == 2


def test_buy_clusters_and_balance_changes():
    trades = [trade(f"w{i}", "buy", 100 * (i + 1), 12) for i in range(4)] + [trade("w0", "sell", 40, 3)]
    t = build_timeline(trades, "1h", NOW, cluster_min=3)
    assert t["summary"]["buy_clusters"] == 1 and any(b["buy_cluster"] and b["buyers"] == 4 for b in t["buckets"])
    changes = {c["wallet"]: c for c in t["wallet_balance_changes"]}
    assert changes["w0"]["net_usd"] == 100 - 40 and changes["w3"]["net_usd"] == 400
    assert t["wallet_balance_changes"][0]["wallet"] == "w3"  # biggest absolute net flow first
    assert build_timeline(trades, "1h", NOW, cluster_min=5)["summary"]["buy_clusters"] == 0


def test_trades_outside_the_window_and_empty_history_are_safe():
    t = build_timeline([trade("w", "buy", 100, 60 * 5)], "1h", NOW)
    assert t["summary"]["buy_usd"] == 0 and t["summary"]["net_pressure"] is None and t["history_starts_at"] is not None
    empty = build_timeline([], "30d", NOW)
    assert len(empty["buckets"]) == 30 and empty["history_starts_at"] is None and empty["wallet_balance_changes"] == []


def test_future_trades_are_ignored():
    t = build_timeline([trade("w", "buy", 100, -30)], "1h", NOW)  # stamped 30 minutes in the future
    assert t["summary"]["buy_usd"] == 0
