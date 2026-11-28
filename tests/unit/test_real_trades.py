"""Real vs fake trades, the received-not-bought share and the clearer Telegram messages."""

from datetime import UTC, datetime, timedelta

import pytest

from app.analyzers import trade_quality as tq
from app.database.models import SmartMoneyTrade
from app.services.inspector import analyze_holders
from app.telegram.formatter import (
    ALERT_INFO,
    format_early_entry_alert,
    format_hot_list,
    format_inspection,
    format_signal_alert,
    format_smart_list,
    format_token_alert,
    format_trades,
    received_line,
)
from tests.unit.test_api_v1 import Env
from tests.unit.test_telegram_denied import hub
from tests.unit.test_telegram_hub import Conversation

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
TOK = "TokenQ" + "1" * 36


def t(wallet, side="buy", usd=500.0, price=1.0, seconds=0, tx=None, tags=None, token=TOK):
    return {"chain": "sol", "wallet": wallet, "side": side, "amount_usd": usd, "price_usd": price, "traded_at": NOW + timedelta(seconds=seconds),
            "tx_hash": tx, "wallet_tags": tags or ["smart_degen"], "token_address": token, "source": "smartmoney", "is_open_or_close": 0}


# ---------------------------------------------------------------- classification

def test_real_trades_pass_untouched():
    rows = [t("A", seconds=0), t("B", "sell", seconds=3600), t("C", seconds=7200)]
    assert tq.classify(rows) == [[], [], []]
    real, filtered, counts = tq.split(rows)
    assert len(real) == 3 and filtered == [] and counts == {}


def test_each_kind_of_fake_is_caught_with_its_reason():
    rows = [
        t("W1", tags=["smart_degen", "wash_trader"]),                                       # 0 wash trader
        t("R", "buy", 1000, seconds=0), t("R", "sell", 950, seconds=60),                      # 1,2 round trip
        t("D1", tx="0xdup"), t("D1", tx="0xdup", seconds=1),                                  # 3 ok, 4 duplicate
        t("N", usd=None, price=None),                                                         # 5 missing data
        t("P", price=500.0),                                                                  # 6 price outlier (median ~1)
        t("OK1", price=1.0, seconds=500), t("OK2", price=1.1, seconds=600), t("OK3", price=0.9, seconds=700),
    ]
    reasons = tq.classify(rows)
    assert "wash_trader" in reasons[0] and "round_trip" in reasons[1] and "round_trip" in reasons[2]
    assert reasons[3] == [] and reasons[4] == ["duplicate"] and "missing_data" in reasons[5] and "price_outlier" in reasons[6]
    assert reasons[7:] == [[], [], []]


def test_round_trip_needs_the_same_wallet_the_same_token_a_short_gap_and_similar_size():
    base = [t("R", "buy", 1000, seconds=0)]
    assert tq.classify(base + [t("R", "sell", 900, seconds=119)])[0] == ["round_trip"]
    assert tq.classify(base + [t("R", "sell", 900, seconds=300)])[0] == []                    # too far apart: a real quick flip
    assert tq.classify(base + [t("R", "sell", 200, seconds=30)])[0] == []                     # very different size: a real partial sell
    assert tq.classify(base + [t("OTHER", "sell", 1000, seconds=30)])[0] == []                # a different wallet is not a round trip
    assert tq.classify(base + [t("R", "sell", 1000, seconds=30, token="Other" + "2" * 36)])[0] == []


def test_dust_is_hidden_only_when_a_minimum_is_given():
    rows = [t("A", usd=10.0), t("B", usd=500.0)]
    assert tq.classify(rows) == [[], []] and tq.classify(rows, min_usd=50) == [["dust"], []]


def test_outlier_check_needs_enough_prices_and_summary_counts_everything():
    few = [t("A", price=1.0), t("B", price=900.0)]
    assert tq.classify(few) == [[], []]                                                       # 2 prices: no median to trust
    rows = [t("R", "buy", 1000), t("R", "sell", 1000, seconds=10), t("B", "buy", 400, seconds=900), t("C", "sell", 100, seconds=1800),
            t("W", tags=["wash_trader"], seconds=2000)]
    real, filtered, counts = tq.split(rows)
    s = tq.summarize(real, filtered, counts)
    assert s["real_trades"] == 2 and s["buys"] == 1 and s["sells"] == 1 and s["net_usd"] == 300
    assert s["hidden_trades"] == 3 and s["hidden_by_reason"] == {"round_trip": 2, "wash_trader": 1} and s["unique_buyers"] == 1


# ---------------------------------------------------------------- the API and the lists

@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def seed_rows(env, rows):
    async def go(session):
        session.add_all(rows)
        await session.commit()

    env.run(go)


def row(i, wallet, side="buy", usd=800.0, minutes_ago=60, tags=None, price=0.01, tx=None):
    return SmartMoneyTrade(trade_key=f"k{i}", chain="sol", source="smartmoney", wallet=wallet, side=side, token_address=TOK, token_symbol="QQ",
                           amount_usd=usd, price_usd=price, is_open_or_close=1 if side == "sell" else 0, tx_hash=tx or f"tx{i}",
                           wallet_tags=tags or ["smart_degen"], traded_at=datetime.now(UTC) - timedelta(minutes=minutes_ago))


def test_trades_endpoint_lists_only_real_trades_and_says_what_it_hid(env):
    seed_rows(env, [row(1, "W1", minutes_ago=50), row(2, "W2", "sell", 300, minutes_ago=40), row(3, "WASH", tags=["wash_trader"], minutes_ago=30),
                    row(4, "RT", usd=700, minutes_ago=20), row(5, "RT", "sell", 690, minutes_ago=19), row(6, "TINY", usd=5, minutes_ago=10)])
    client = env.client()
    body = client.get(f"/api/v1/tokens/{TOK}/trades").json()
    assert [x["wallet"] for x in body["data"]] == ["W2", "W1"]                                       # newest first, only the real ones
    s = body["meta"]["summary"]
    assert s["real_trades"] == 2 and s["hidden_trades"] == 4 and s["hidden_by_reason"]["wash_trader"] == 1
    assert s["hidden_by_reason"]["round_trip"] == 2 and s["hidden_by_reason"]["dust"] == 1 and "not every trade" in body["meta"]["note"]
    assert body["data"][0]["closes_position"] is True and body["data"][1]["closes_position"] is False
    shown = client.get(f"/api/v1/tokens/{TOK}/trades?show_filtered=true").json()["data"]
    assert len(shown) == 6 and sum(1 for x in shown if x["filtered_reasons"]) == 4
    assert [x["side"] for x in client.get(f"/api/v1/tokens/{TOK}/trades?side=sell").json()["data"]] == ["sell"]
    assert client.get(f"/api/v1/tokens/{TOK}/trades?min_usd=0").json()["meta"]["summary"]["real_trades"] == 3          # the dust trade counts when asked
    assert client.get("/api/v1/tokens/" + "Nope" * 9 + "/trades").json()["error"]["code"] == "not_found"


def test_fake_trades_do_not_count_in_consensus_or_the_smart_money_lists(env):
    seed_rows(env, [row(i, f"W{i}", minutes_ago=30 + i) for i in range(2)] + [row(10 + i, f"WASH{i}", tags=["wash_trader"], minutes_ago=20 + i) for i in range(3)])
    client = env.client()
    consensus = client.get(f"/api/v1/tokens/{TOK}/consensus").json()["data"]["consensus"]
    assert consensus["buyer_wallets"] == 2                                                         # three wash wallets would have made it 5
    tokens = client.get("/smart-money/tokens?window_minutes=240").json()
    flat = tokens if isinstance(tokens, list) else tokens.get("tokens") or tokens.get("rows") or []
    mine = [x for x in flat if x.get("address") == TOK]
    assert mine and mine[0]["buyers"] == 2
    feed = client.get("/smart-money/feed?limit=50").json()
    wallets = {x["wallet"] for x in (feed if isinstance(feed, list) else feed.get("trades") or feed.get("rows") or [])}
    assert not any(w.startswith("WASH") for w in wallets)


# ---------------------------------------------------------------- received, not bought

def holder(address, pct, origin, sender=None, tags=None):
    base = {"address": address, "amount_percentage": pct, "tags": [], "maker_token_tags": tags or []}
    if origin == "received":
        base.update({"transfer_in": True, "token_transfer_in": {"address": sender}})
    else:
        base.update({"buy_volume_cur": 100})
    return base


def test_received_share_wallet_count_and_top_receivers_are_reported():
    a = analyze_holders([holder("A" * 40, 0.10, "received", "S" * 40), holder("B" * 40, 0.05, "received", "S" * 40), holder("C" * 40, 0.20, "bought"),
                         holder("D" * 40, 0.02, "received", "T" * 40)])
    m = a["metrics"]
    assert m["received_pct"] == pytest.approx(0.17, abs=1e-4) and m["received_wallets"] == 3 and m["bought_pct"] == pytest.approx(0.20)
    assert [r["address"] for r in m["received_top"]] == ["A" * 40, "B" * 40, "D" * 40] and m["received_top"][0]["received_from"] == "S" * 40
    none = analyze_holders([holder("C" * 40, 0.2, "bought")])["metrics"]
    assert none["received_wallets"] == 0 and none["received_top"] == []


def test_received_line_says_it_in_plain_words():
    text = received_line({"received_pct": 0.342, "received_wallets": 9, "received_top": [{"address": "A" * 40, "pct": 0.082, "received_from": "S" * 40}]})
    assert "34.2%" in text and "9 wallets" in text and "never bought" in text and "8.2%" in text and "from" in text
    assert "none of the top holders" in received_line({"received_pct": 0, "received_wallets": 0})
    assert "1 wallet " in received_line({"received_pct": 0.05, "received_wallets": 1, "received_top": []})


def test_the_check_message_contains_the_received_line():
    holders = analyze_holders([holder("A" * 40, 0.3, "received", "S" * 40), holder("C" * 40, 0.1, "bought")])
    report = {"verdict": {"level": "caution", "label": "CAUTION", "reasons": []}, "chain": "sol", "symbol": "QQ", "address": TOK, "holders": holders,
              "security": {}, "holder_count": 10}
    assert "Received, not bought" in format_inspection(report) and "30.0%" in format_inspection(report)


# ---------------------------------------------------------------- clearer messages

def test_every_alert_type_has_a_title_a_meaning_and_what_to_check():
    for kind in ALERT_INFO:
        msg = format_token_alert(kind, {"text": "something <b>happened</b>", "chain": "sol", "address": TOK, "symbol": "QQ", "usdValue": 4200})
        assert "What happened:" in msg and "What this means:" in msg and "Check first:" in msg and "/check" in msg and "/trades" in msg
        assert "&lt;b&gt;happened" in msg and "<b>happened" not in msg                       # the text is escaped
        assert "not financial advice" in msg and TOK in msg
    smart = format_token_alert("GMGN_SMART_MONEY", {"text": "3 smart wallets bought", "chain": "sol", "address": TOK, "symbol": "QQ", "usdValue": 4200})
    assert "SMART MONEY CLUSTER" in smart and "Smart-money buying:</b> $4" in smart and "smart money or KOL" in smart
    assert "Market cap" in format_token_alert("GMGN_HOT_TOKEN", {"text": "x", "usdValue": 1_250_000, "address": TOK})
    unknown = format_token_alert("GMGN_SOMETHING_NEW", {"text": "x"})
    assert "SOMETHING NEW" in unknown and "What this means:" in unknown and "Check first" not in unknown      # no address: nothing to check


def test_lists_and_round_two_alerts_explain_themselves():
    hot = format_hot_list([{"chain": "sol", "address": TOK, "symbol": "QQ", "heat": 60, "reasons": [], "flags": []}])
    assert "Heat =" in hot and "not a buy signal" in hot
    smart_text = format_smart_list([{"chain": "sol", "address": TOK, "symbol": "QQ", "buyers": 3, "smart_buyers": 3, "kol_buyers": 0, "sellers": 0,
                                           "exits": 0, "buy_usd": 3000, "sell_usd": 0, "net_usd": 3000, "level": "strong", "score": 60, "flags": [],
                                           "span_minutes": 10, "minutes_since_last_buy": 2, "first_buy_at": "x", "last_buy_at": "y",
                                           "avg_buy_price_usd": 1, "full_opens": 0, "buy_count": 3, "launchpad": None}])
    assert "smart money or KOL" in smart_text and "not a prediction" in smart_text
    signal = format_signal_alert({"token_symbol": "QQ", "chain": "sol", "token_address": TOK, "level": "strong", "score": 70, "independent_buyers": 4,
                                  "entry_price": 0.01, "reasons": ["+30 voters"]})
    assert "What this means:" in signal and "do NOT share a funder" in signal and "/check" in signal
    early = format_early_entry_alert({"token_symbol": "QQ", "chain": "sol", "token_address": TOK, "wallet": "W" * 40, "delay_seconds": 300, "score": 80})
    assert "What this means:" in early and "young token" in early


def test_trades_message_shows_real_trades_and_the_hidden_count():
    summary = {"real_trades": 5, "buys": 3, "sells": 2, "buy_usd": 3000.0, "sell_usd": 900.0, "net_usd": 2100.0, "unique_buyers": 3, "unique_sellers": 2,
               "hidden_trades": 4, "hidden_by_reason": {"wash_trader": 3, "round_trip": 1}}
    rows = [{"side": "sell", "usd": 900.0, "wallet": "W" * 40, "wallet_name": "Whale", "closes_position": True},
            {"side": "buy", "usd": 1200.0, "wallet": "X" * 40, "wallet_name": None, "closes_position": False}]
    msg = format_trades("QQ", "sol", TOK, rows, summary)
    assert "Real trades · QQ" in msg and "5</b> real trades" in msg and "🟢 3 buys" in msg and "🔴 2 sells" in msg
    assert "4 fake or meaningless trades hidden" in msg and "3 wash-trader wallets" in msg and "1 same-wallet buy+sell" in msg
    assert "🔴 SELL $900 · Whale · closed the whole position" in msg and "🟢 BUY  $1.2K" in msg
    assert "not every trade" in msg
    clean = format_trades("QQ", "sol", TOK, [], {**summary, "hidden_trades": 0, "hidden_by_reason": {}, "real_trades": 0, "buys": 0, "sells": 0})
    assert "hidden" not in clean and "No real trades" in clean


async def test_trades_command_end_to_end(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.migrate import ensure_schema

    url = f"sqlite+aiosqlite:///{tmp_path / 't.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        s.add_all([row(1, "W1", minutes_ago=50), row(2, "WASH", tags=["wash_trader"], minutes_ago=40), row(3, "W3", "sell", 400, minutes_ago=30)])
        await s.commit()
    h = hub()
    h._session_factory = factory
    chat = Conversation(monkeypatch, h)
    reply = await chat.say("boss_user", f"/trades {TOK}")
    assert "Real trades" in reply and "2</b> real trades" in reply and "1 fake or meaningless trades hidden" in reply and "wash-trader" in reply
    assert "No smart-money" in await chat.say("boss_user", "/trades " + "Z" * 40)
    assert "Usage" in await chat.say("boss_user", "/trades")
    assert "not on the access list" in await chat.say("stranger_x", f"/trades {TOK}")
    await engine.dispose()
