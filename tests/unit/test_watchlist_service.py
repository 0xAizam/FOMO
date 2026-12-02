"""Unit tests for the watchlist refresh service."""

from app.services.watchlist_service import _flatten_price_block, _is_moving


def test_flatten_price_block_computes_percent_changes():
    """`token info` nests a price block with per-window references; the
    flattened row must expose price, 5m/1h/24h changes and volumes."""
    row: dict = {}
    info = {"price": {
        "price": "0.22", "price_5m": "0.20", "price_1h": "0.10", "price_24h": "0.05",
        "volume_5m": "100", "volume_1h": "500", "volume_24h": "9000",
        "swaps_24h": 1234,
    }}
    _flatten_price_block(info, row)
    assert row["price_usd"] == 0.22
    assert row["change_5m"] == 10.0
    assert row["change_1h"] == 120.0
    assert row["change_24h"] == 340.0
    assert row["volume_5m"] == 100.0
    assert row["volume_1h"] == 500.0
    assert row["volume_usd"] == 9000.0
    assert row["swaps"] == 1234


def test_flatten_price_block_ignores_missing_block():
    row: dict = {}
    _flatten_price_block({}, row)
    assert row == {}


def test_is_moving_threshold():
    assert _is_moving({"change_5m": 12.0}) is True
    assert _is_moving({"change_1h": -10.0}) is True
    assert _is_moving({"change_5m": 9.9, "change_1h": -3.0}) is False
    assert _is_moving({}) is False


def test_market_cap_comes_from_supply_and_is_never_invented():
    from app.services.watchlist_service import _fill_market_cap

    row = {"price_usd": 0.5}
    _fill_market_cap({"circulating_supply": "2000000", "total_supply": "9000000"}, row)
    assert row["market_cap_usd"] == 1_000_000 and row["market_cap_source"] == "price x supply"
    only_total = {"price_usd": 2.0}
    _fill_market_cap({"total_supply": "1000"}, only_total)
    assert only_total["market_cap_usd"] == 2000
    known = {"price_usd": 1.0, "market_cap_usd": 7}
    _fill_market_cap({"circulating_supply": "100"}, known)
    assert known["market_cap_usd"] == 7                       # the provider's own number wins
    nothing = {"price_usd": 1.0}
    _fill_market_cap({}, nothing)
    assert "market_cap_usd" not in nothing                    # no supply: stays empty


def test_the_watchlist_fills_gaps_from_stored_data_and_counts_smart_wallets_itself(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.database.models import FeedSnapshot, SmartMoneyTrade, TokenSnapshot, WatchlistItem
    from tests.unit.test_api_v1 import Env

    env = Env(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    token, other = "WatchTok" + "1" * 34, "OtherTok" + "2" * 34

    def trade(i, wallet, side, usd, tok=token, minutes=30):
        return SmartMoneyTrade(trade_key=f"w{i}", chain="sol", source="smartmoney", wallet=wallet, side=side, token_address=tok, token_symbol="WT", amount_usd=usd,
                               price_usd=1.0, is_open_or_close=0, traded_at=now - timedelta(minutes=minutes))

    async def seed(session):
        session.add_all([WatchlistItem(chain="sol", address=token, symbol="WT", payload={"price_usd": 1.0, "smart_degen_count": None}),
                         WatchlistItem(chain="sol", address=other, symbol="OT", payload={"price_usd": 1.0}),
                         FeedSnapshot(key="hot_tokens", payload=[{"chain": "sol", "address": token, "market_cap_usd": 420_000, "smart_degen_count": 9}]),
                         TokenSnapshot(chain="sol", token_address=other, at=now, market_cap_usd=88_000),
                         trade(1, "W1", "buy", 3000), trade(2, "W2", "buy", 1000), trade(3, "W3", "sell", 500), trade(4, "W1", "sell", 100, minutes=2000),
                         trade(5, "W9", "buy", 800, tok="Unrelated" + "3" * 33)])
        await session.commit()

    env.run(seed)
    rows = {r["symbol"]: r for r in env.client().get("/watchlist").json()}
    wt, ot = rows["WT"], rows["OT"]
    assert wt["market_cap_usd"] == 420_000 and wt["market_cap_source"] == "hot-token list"
    assert (wt["smart_buyers_24h"], wt["smart_sellers_24h"], wt["smart_net_usd_24h"]) == (2, 1, 3500) and wt["smart_degen_count"] == 9
    assert ot["market_cap_usd"] == 88_000 and ot["market_cap_source"] == "stored snapshot" and ot["smart_buyers_24h"] == 0 and ot["smart_net_usd_24h"] == 0
    env.close()
