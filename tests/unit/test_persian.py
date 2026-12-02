"""Persian messages: right-to-left marks, translated post-mortems, per-chat language, and the dashboard's language support."""

import asyncio
import re
from pathlib import Path

from app.analyzers import picks as pk
from app.config.settings import Settings
from app.telegram import formatter_fa as fa
from app.telegram.bot import HELP, TelegramHub

F = {"entry_price": 1.0, "liquidity_usd": 40_000.0, "market_cap_usd": 300_000, "holders": 812, "net_usd": 15000.0, "buy_usd": 20000.0, "sell_usd": 5000.0, "independent_buyers": 6,
     "consensus_score": 70, "consensus_level": "strong", "good_trader_buyers": 2, "risk_score": 15, "risk_level": "low", "top10_holder_rate": 0.2, "bundler_rate": 0.05,
     "sniper_count": 2, "history_snapshots": 6, "liquidity_trend_ok": True, "change_1h": 20.0}


def pick():
    scored = pk.score_pick({**F, "history_snapshots": 0})
    lv = pk.plan_levels(1.0, 15)
    return {"chain": "sol", "token_address": "T" * 40, "symbol": "PKX", "score": scored["score"], "entry_price": 1.0, "target1": lv["target1"], "target2": lv["target2"], "stop": lv["stop"],
            "target1_pct": 0.25, "target2_pct": 0.6, "stop_pct": -0.18, "horizon_hours": 48, "contributions": scored["contributions"], "model_version": 3, "reasons": ["thin liquidity"]}


def test_every_persian_line_starts_with_a_right_to_left_mark_and_has_the_numbers():
    p = pick()
    text = fa.format_pick_message_fa(p, {**F, "_missing": ["history"]})
    for needle in ("پیک رادار", "برنامه", "هدف ۱", "هدف ۲", "استاپ", "چرا انتخاب شد", "کیف پول هوشمند مستقل", "تریدرهای خوب", "نقدینگی", "هنوز زود است", "امتیاز چگونه ساخته شد",
                   "تعداد کیف‌های هوشمند مستقل", "حواستان باشد", "داده‌ای نیست برای", "توصیه مالی نیست"):
        assert needle in text, needle
    assert all(line.startswith(fa.RLM) for line in text.split("\n") if line) and len(text) < 4000 and "T" * 40 in text


def test_the_story_sentences_are_translated_and_unknown_text_is_left_alone():
    sold = {"smart_sell_usd": 9000, "smart_buy_usd": 1000, "smart_sellers": 3, "liquidity_first": 50_000, "liquidity_min": 30_000, "liquidity_last": 32_000, "holders_first": 400, "holders_last": 380}
    story = pk.postmortem({"entry": 1.0, "target1": 1.25, "target2": 1.6, "stop": 0.82, "result": "stopped", "hours_to_close": 4.6, "max_price": 1.03, "min_price": 0.79, "final_price": 0.8,
                           "features": {"good_trader_buyers": 0, "change_1h": 55}, "contributions": [{"factor": "breadth", "strength": 0.8}, {"factor": "liquidity", "strength": 0.2}]}, sold)
    res = fa.format_pick_result_fa({**pick(), "result": "stopped", "realised_return": -0.21, "max_price": 1.03, "min_price": 0.79, "story": story, "lesson": ["thin liquidity"]})
    for needle in ("نتیجه پیک", "استاپ خورد", "-21.0٪", "چه اتفاقی افتاد", "استاپ (-18٪) بعد از 4 ساعت و 36 دقیقه فعال شد", "فروخت", "نقدینگی از $50,000 به $30,000", "هولدرها از 400 به 380",
                   "قوی هنگام ورود: تعداد کیف‌های هوشمند مستقل", "رادار چه یاد می‌گیرد", "نقدینگی کم"):
        assert needle in res, needle
    assert not re.search(r"After the entry|The stop \(", res)
    assert fa.tr("something we never wrote") == "something we never wrote"


def test_history_picks_good_traders_and_help_in_persian():
    data = {"wins": 2, "losses": 1, "total": 3, "items": [{"kind": "pick", "outcome": "loss", "symbol": "MORPH", "chain": "robinhood", "token_address": "M" * 40, "summary": "stop hit", "return": -0.21,
                                                          "lesson": ["thin liquidity"]}, {"kind": "signal", "outcome": "win", "symbol": "ABC", "chain": "sol", "token_address": "A" * 40,
                                                                                           "summary": "best evaluated horizon: +12%", "return": 0.12}]}
    h = fa.format_history_fa(data)
    assert "تاریخچه" in h and "2 برد" in h and "استاپ خورد" in h and "نقدینگی کم" in h and "بهترین افق ارزیابی‌شده" in h and "-21٪" in h
    record = {"judged": 3, "wins": 2, "win_rate": 0.667, "avg_realised_return": 0.07, "model": {"lessons": {"thin liquidity": 1}}}
    pk_text = fa.format_picks_fa([{**pick(), "current_return": 0.04}], record)
    assert "پیک‌های رادار" in pk_text and "سابقه عملکرد" in pk_text and "2 از 3" in pk_text and "نقدینگی کم" in pk_text
    assert "/lang" in fa.HELP_FA and "/lang" in HELP and "داغ" in fa.HELP_FA
    assert "هنوز کیف پولی" in fa.format_good_traders_fa([])


def test_each_chat_gets_its_own_language(monkeypatch):
    hub = TelegramHub(Settings(_env_file=None, telegram_bot_token="123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"))
    hub.chats.update({1, 2})
    hub.langs[2] = "fa"
    sent = []

    class Bot:
        async def send_message(self, chat, text, **kw):
            sent.append((chat, text))

    monkeypatch.setattr(hub, "_get_bot", lambda: Bot())
    assert asyncio.run(hub.send("english text", html=True, fa="متن فارسی")) is True
    assert dict(sent) == {1: "english text", 2: "متن فارسی"}
    sent.clear()
    asyncio.run(hub.send("english only", html=True))                       # messages without a Persian version go out in English to everyone
    assert {t for _, t in sent} == {"english only"} and hub.lang_of(99) == "en"


def test_the_dashboard_switches_direction_and_has_a_language_button():
    html = Path("app/web/index.html").read_text(encoding="utf-8")
    for needle in ('id="lang"', 'document.documentElement.dir=LANG==="fa"?"rtl":"ltr"', "html[dir=rtl] #drawer", "const FA={", "const FA_RX=[", "fomo_lang", "language_code"):
        assert needle in html, needle
    assert "margin-right:12px" not in html and "float:right" not in html            # direction-aware (logical) styles only
