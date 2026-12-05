"""Persian (right-to-left) versions of the main Telegram messages: picks, results, history, good traders and help.

Every line starts with a right-to-left mark so Telegram aligns it to the right even when it begins with an emoji or a number.
Sentences that the analysers write in English (reasons, post-mortems, lessons) are translated by pattern; numbers are kept as they are."""

from __future__ import annotations

import re
from html import escape
from typing import Any

from app.telegram.formatter import (
    CHAIN_EMOJI,
    DIVIDER,
    _bar,
    _price,
    alert_points,
    level_lines,
    market_lines,
    money,
    short,
    token_links,
    token_social,
)

RLM = "‏"

FACTOR_FA = {
    "breadth": "تعداد کیف‌های هوشمند مستقل", "volume": "پول هوشمندِ واردشده", "consensus": "توافق پول هوشمند", "good_traders": "کیف‌های تریدر خوب",
    "net_buying": "خرید خالص", "liquidity": "نقدینگی", "risk": "بررسی ریسک", "holders": "ساختار هولدرها", "history": "تاریخچه قیمت/نقدینگی خودمان", "momentum": "زمان‌بندی ورود",
}

_RX: list[tuple[re.Pattern[str], str]] = [(re.compile(a), b) for a, b in [
    (r"(\d+) independent smart-money wallets bought \(consensus ([a-z_ ]+), score ([\d.]+)\)", r"\1 کیف پول مستقل پول هوشمند خریده‌اند (اجماع \2، امتیاز \3)"),
    (r"(\d+) wallet\(s\) from the good-trader database are in it", r"\1 کیف پول از دیتابیس تریدرهای خوب در آن است"),
    (r"smart money net ([+\-$\d,.KMB]+) \(bought ([$\d,.KMB]+)\)", r"خالص پول هوشمند \1 (خرید \2)"),
    (r"^liquidity (\$[\d,.KMB]+)", r"نقدینگی \1"),
    (r"1h change ([+\-\d]+)% - still early", r"تغییر ۱ ساعته \1٪ - هنوز زود است"), (r"1h change ([+\-\d]+)% - already moving", r"تغییر ۱ ساعته \1٪ - قبلاً حرکت کرده"),
    (r"^risk score ([\d.]+)", r"امتیاز ریسک \1"), (r"^no data for: (.+)$", r"داده‌ای نیست برای: \1"),
    (r"The stop \((-?\d+)%\) was hit after (.+)\.", r"استاپ (\1٪) بعد از \2 فعال شد."),
    (r"Target (\d) \(\+(\d+)%\) was reached after (.+)\.", r"هدف \1 (+\2٪) بعد از \3 دیده شد."),
    (r"The best it ever did was \+(\d+)%: the idea never worked, the price went almost straight down\.", r"بهترین عملکردش +\1٪ بود: ایده هرگز کار نکرد و قیمت تقریباً مستقیم پایین رفت."),
    (r"It first rose to \+(\d+)% and then reversed - it worked for a while, so the target may have been too far\.", r"ابتدا تا +\1٪ بالا رفت و بعد برگشت - مدتی کار کرد، پس شاید هدف خیلی دور بود."),
    (r"It failed fast \(under two hours\), which usually means the entry came into selling, not before buying\.", r"سریع شکست خورد (کمتر از دو ساعت)؛ معمولاً یعنی ورود در میانه فروش بوده نه پیش از خرید."),
    (r"On the way it dipped to (-?\d+)% \(the stop was (-?\d+)%\), so the stop was not far away\.", r"در مسیر تا \1٪ افت کرد (استاپ \2٪ بود)، پس استاپ دور نبود."),
    (r"It never dropped more than (\d+)% below the entry before getting there: a clean move\.", r"پیش از رسیدن به هدف هرگز بیش از \1٪ زیر ورود نرفت: حرکتی تمیز."),
    (r"The highest price seen was \+(\d+)%, above the target: a trader who took profit at the target left some on the table\.", r"بالاترین قیمت +\1٪ بود، بالاتر از هدف: کسی که در هدف سود گرفته مقداری را جا گذاشته."),
    (r"Neither target nor stop was reached in the time window\.", r"در بازه زمانی نه به هدف رسید نه به استاپ."),
    (r"At the end the price was ([+\-]\d+)% from the entry \(peak ([+\-]\d+)%, low ([+\-]\d+)%\)\.", r"در پایان قیمت \1٪ نسبت به ورود بود (اوج \2٪، کف \3٪)."),
    (r"At the end the price was ([+\-]\d+)% from the entry\.", r"در پایان قیمت \1٪ نسبت به ورود بود."),
    (r"After the entry smart money SOLD (\$[\d,]+) \((\d+) wallets?\) and bought only (\$[\d,]+): selling pressure from tracked wallets\.", r"بعد از ورود پول هوشمند \1 فروخت (\2 کیف پول) و فقط \3 خرید: فشار فروش از کیف‌های تحت نظر."),
    (r"After the entry smart money kept buying \((\$[\d,]+) bought, (\$[\d,]+) sold\)\.", r"بعد از ورود پول هوشمند به خرید ادامه داد (\1 خرید، \2 فروش)."),
    (r"No smart-money trade of this token was stored after the entry\.", r"بعد از ورود هیچ معامله پول هوشمندی از این توکن ذخیره نشده."),
    (r"Liquidity fell from (\$[\d,]+) to (\$[\d,]+) \((-?\d+)%\) - the pool was shrinking\.", r"نقدینگی از \1 به \2 (\3٪) افت کرد - استخر کوچک می‌شد."),
    (r"Liquidity stayed healthy \((\$[\d,]+) at entry, lowest (\$[\d,]+), now (\$[\d,]+)\)\.", r"نقدینگی سالم ماند (\1 هنگام ورود، کمترین \2، اکنون \3)."),
    (r"Holders went from ([\d,]+) to ([\d,]+) \(([+\-]\d+)%\)\.", r"هولدرها از \1 به \2 رسیدند (\3٪)."),
    (r"Strong at entry: (.+)\.", r"قوی هنگام ورود: \1."), (r"Weak at entry: (.+)\.", r"ضعیف هنگام ورود: \1."),
    (r"Nothing was strong at entry: the pick rested on average evidence\.", r"هیچ‌چیز هنگام ورود قوی نبود: پیک روی شواهد متوسط بنا شده بود."),
    (r"No evidence was weak at entry\.", r"هیچ شاهدی هنگام ورود ضعیف نبود."),
    (r"No good-trader-database wallet was in it\.", r"هیچ کیف پولی از دیتابیس تریدرهای خوب در آن نبود."),
    (r"The price had already risen (\d+)% in the last hour when it was picked\.", r"هنگام انتخاب، قیمت در ۱ ساعت گذشته \1٪ رشد کرده بود."),
    (r"^thin liquidity$", r"نقدینگی کم"), (r"^no good-trader wallets were involved$", r"هیچ کیف پول تریدر خوبی درگیر نبود"),
    (r"^entered after a big one-hour run-up$", r"ورود بعد از رشد بزرگ یک‌ساعته"), (r"^stopped within two hours \(fast failure\)$", r"ظرف دو ساعت استاپ خورد (شکست سریع)"),
    (r"^elevated risk score$", r"امتیاز ریسک بالا"), (r"^only the minimum four independent buyers$", r"فقط حداقل چهار خریدار مستقل"),
    (r"^it did rise 12%\+ first: the target may be too far$", r"ابتدا ۱۲٪+ بالا رفت: شاید هدف خیلی دور است"), (r"^no stored factor stands out$", r"هیچ عامل ذخیره‌شده‌ای برجسته نیست"),
    (r"^Still open\.$", r"هنوز باز است."), (r"^No usable price data to judge this pick\.$", r"داده قیمت قابل‌استفاده‌ای برای قضاوت این پیک نیست."),
    (r"^GMGN trending (\w+) #(\d+)$", r"ترند GMGN بازه \1 رتبه \2"),
    (r"^(\d+) smart \+ (\d+) KOL wallets bought (\$[\d,.KMB]+) \[([a-z_]+)\]$", r"\1 کیف هوشمند + \2 KOL به ارزش \3 خریدند [\4]"),
    (r"^(\d+) smart wallets hold/traded$", r"\1 کیف هوشمند نگه داشته یا معامله کرده‌اند"),
    (r"(\d+) min\b", r"\1 دقیقه"), (r"(\d+)h (\d+)m", r"\1 ساعت و \2 دقیقه"),
]]
_FACTORS = {k: v for k, v in FACTOR_FA.items()}


def tr(text: str) -> str:
    out = text
    for rx, rep in _RX:
        out = rx.sub(rep, out)
    for k, v in _FACTORS.items():
        out = re.sub(rf"\b{k}\b", v, out)
    return out


def _l(*lines: str) -> str:
    return "\n".join(RLM + ln if ln else "" for ln in lines)


def _fa_why(f: dict[str, Any]) -> list[str]:
    out = []
    if f.get("independent_buyers"):
        out.append(f"🧠 <b>{f['independent_buyers']} کیف پول هوشمند مستقل</b> آن را خریده‌اند (اجماع {escape(str(f.get('consensus_level') or '؟'))}، امتیاز {float(f.get('consensus_score') or 0):.0f}/۱۰۰). کیف‌های مرتبط یک رأی حساب می‌شوند، پس این توافق واقعی است نه یک اپراتور.")
    if f.get("good_trader_buyers"):
        out.append(f"🏆 <b>{f['good_trader_buyers']} کیف پول از دیتابیس تریدرهای خوب</b> در آن است: کیف‌هایی که سابقاً پیش از پامپ وارد و پیش از دامپ خارج شده‌اند.")
    elif f.get("good_trader_buyers") == 0:
        out.append("🏆 هنوز کیف پولی از دیتابیس تریدرهای خوب در آن نیست (تصمیم روی شواهد دیگر استوار است).")
    if f.get("buy_usd"):
        out.append(f"💵 پول هوشمند در ۲۴ ساعت گذشته <b>خالص {money(f.get('net_usd'))}</b> وارد کرده (خرید {money(f.get('buy_usd'))}، فروش {money(f.get('sell_usd'))}): پول به داخل می‌آید.")
    if f.get("liquidity_usd"):
        out.append(f"💧 نقدینگی <b>{money(f['liquidity_usd'])}</b>" + (f"، ارزش بازار {money(f['market_cap_usd'])}" if f.get("market_cap_usd") else "") + (f"، {int(f['holders']):,} هولدر" if f.get("holders") else "") + " - عمق کافی برای ورود و خروج با مبلغ کوچک.")
    if f.get("change_1h") is not None:
        c = float(f["change_1h"])
        out.append(f"⏱ قیمت در ۱ ساعت گذشته {c:+.0f}٪ - " + ("<b>هنوز زود است</b> و تعقیب یک حرکت عمودی نیست." if c < 40 else "قبلاً حرکت کرده؛ ورود دیرهنگام پرخطرتر است."))
    parts = []
    if f.get("top10_holder_rate") is not None:
        parts.append(f"۱۰ هولدر برتر {float(f['top10_holder_rate']) * 100:.0f}٪")
    if f.get("bundler_rate") is not None:
        parts.append(f"باندلرها {float(f['bundler_rate']) * 100:.0f}٪")
    if f.get("sniper_count") is not None:
        parts.append(f"{int(f['sniper_count'])} اسنایپر")
    if parts:
        out.append("👥 هولدرها: " + "، ".join(parts) + ".")
    if f.get("risk_score") is not None:
        out.append(f"🛡 امتیاز موتور ریسک <b>{float(f['risk_score']):.0f}</b> ({escape(str(f.get('risk_level') or 'نامشخص'))})؛ هیچ پرچم هانی‌پات، ترید ساختگی یا مسدودی ندارد.")
    else:
        out.append("🛡 پرچم هانی‌پات، ترید ساختگی یا مسدودی ندارد؛ موتور کامل ریسک برای این پیک خوانده نشد.")
    if (f.get("history_snapshots") or 0) >= 3:
        out.append(f"📈 اسنپ‌شات‌های خودمان ({f['history_snapshots']}): " + ("نقدینگی پایدار، بدون برداشت از استخر." if f.get("liquidity_trend_ok") else "پایداری نقدینگی تأیید نشده."))
    return out


def format_pick_message_fa(p: dict[str, Any], f: dict[str, Any] | None = None) -> str:
    f = f or {}
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    rr = abs(p["target1_pct"] / p["stop_pct"]) if p.get("stop_pct") else None
    lines = [f"⭐ <b>پیک رادار</b> · <b>{name}</b> {CHAIN_EMOJI.get(p['chain'], '')}<i>{escape(p['chain'])}</i>", DIVIDER, f"<b>امتیاز {p['score']:.0f} از ۱۰۰</b>  {_bar(p['score'])}", "",
             "<b>📍 برنامه</b>", f"ورود ≈ <code>{_price(p['entry_price'])}</code>", *[x for x in [token_social(p["chain"], p["token_address"])] if x],
             f"🎯 هدف ۱  <code>{_price(p['target1'])}</code>  <b>+{p['target1_pct'] * 100:.0f}٪</b>", f"🎯 هدف ۲  <code>{_price(p['target2'])}</code>  <b>+{p['target2_pct'] * 100:.0f}٪</b>",
             f"🛑 استاپ  <code>{_price(p['stop'])}</code>  <b>{p['stop_pct'] * 100:.0f}٪</b>", f"⏳ اعتبار {p['horizon_hours']} ساعت" + (f" · نسبت سود به ضرر ≈ {rr:.1f}" if rr else ""), "",
             *level_lines(f.get("levels"), tr_levels, LEVEL_LABELS_FA),
             *market_lines({"market_cap_usd": f.get("market_cap_usd"), "liquidity_usd": f.get("liquidity_usd"), "holders": f.get("holders"),
                            "change_5m": f.get("change_5m"), "change_1h": f.get("change_1h")}, MARKET_LABELS_FA, "<b>📊 بازار هنگام ورود</b>"), "",
             "<b>✅ چرا انتخاب شد</b>", *_fa_why(f), ""]
    if p.get("contributions"):
        lines.append("<b>📊 امتیاز چگونه ساخته شد</b>")
        for c in p["contributions"]:
            lines.append(f"<code>{_bar(c['strength'] * 100, 5)}</code> {FACTOR_FA.get(c['factor'], c['factor'])} {c['points']:.0f}/{c['max_points']:.0f}")
    warn = []
    missing = [FACTOR_FA.get(n, n) for n in (f.get("_missing") or [])]
    if missing:
        warn.append("داده‌ای نیست برای: " + "، ".join(missing) + " (امتیاز به همین دلیل کم شده است)")
    if (f.get("liquidity_usd") or 0) < 50_000:
        warn.append("نقدینگی متوسط است: لغزش قیمت می‌تواند زیاد باشد")
    if (f.get("change_1h") or 0) >= 40:
        warn.append("قیمت در ساعت گذشته قبلاً شدید حرکت کرده")
    lines += ["", "<b>⚠️ حواستان باشد</b>", *[f"• {escape(w)}" for w in warn], "• استاپ برنامه خروج است: اگر قیمت به آن برسد ایده اشتباه بوده.",
              "• هدف‌ها آماری‌اند و از پیک‌های قبلی یاد گرفته شده‌اند، نه وعده.", f"• مدل نسخه {p.get('model_version', 0)}: رادار این پیک را با کندل‌های واقعی بررسی می‌کند و نتیجه را همین‌جا می‌گوید.", "",
              f"<code>{escape(p['token_address'])}</code>", token_links(p["chain"], p["token_address"], socials=False), "<i>فقط اطلاعات است، توصیه مالی نیست. خودتان هم بررسی کنید.</i>"]
    return _l(*lines)[:4000]


def format_pick_result_fa(p: dict[str, Any]) -> str:
    label = {"target1": ("✅", "به هدف ۱ رسید"), "target2": ("🚀", "به هدف ۲ رسید"), "stopped": ("❌", "استاپ خورد"), "expired": ("⏱", "بازه زمانی تمام شد"), "nodata": ("❔", "داده کندل نبود")}
    icon, text = label.get(p.get("result"), ("📋", "بسته شد"))
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    lines = [f"{icon} <b>نتیجه پیک</b> · <b>{name}</b> <i>{escape(p['chain'])}</i>", DIVIDER, f"<b>{text}</b>", f"ورود <code>{_price(p['entry_price'])}</code>"]
    if p.get("realised_return") is not None:
        lines.append(f"نتیجه اگر دقیقاً طبق برنامه عمل می‌شد: <b>{p['realised_return'] * 100:+.1f}٪</b> (پس از ۳٪ هزینه)")
    if p.get("max_price"):
        lines.append(f"بالاترین {_price(p['max_price'])} ({(p['max_price'] / p['entry_price'] - 1) * 100:+.0f}٪) · پایین‌ترین {_price(p['min_price'])} ({(p['min_price'] / p['entry_price'] - 1) * 100:+.0f}٪)")
    story = p.get("story") or {}
    if story:
        lines += ["", "<b>🔍 چه اتفاقی افتاد</b>", *[f"• {escape(tr(x))}" for x in story.get("what_happened", [])], "", "<b>📡 بعد از ورود</b>", *[f"• {escape(tr(x))}" for x in story.get("after_entry", [])],
                  "", "<b>🧾 هنگام ورود</b>", *[f"• {escape(tr(x))}" for x in story.get("at_entry", [])]]
    if p.get("lesson"):
        lines += ["", "<b>📚 رادار چه یاد می‌گیرد</b>", *[f"• {escape(tr(x))}" for x in p["lesson"]]]
    lines += ["", "<i>هر نتیجه، خوب یا بد، میزان اعتماد رادار به هر نوع شاهد را تنظیم می‌کند.</i>"]
    return _l(*lines)[:4000]


def format_smart_exit_fa(p: dict[str, Any]) -> str:
    x = (p.get("features") or {}).get("smart_exit") or {}
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    return _l(
        f"⚠️ <b>اسمارت‌مانی دارد می‌فروشد</b> · <b>{name}</b> <i>{escape(p['chain'])}</i>", DIVIDER,
        f"{x.get('wallets', '?')} ولت اسمارت‌مانی بعد از ساخته شدن این پیک حدود {money(x.get('sold_usd'))} فروختند.",
        f"ورود <code>{_price(p['entry_price'])}</code> · استاپ <code>{_price(p['stop'])}</code> · هدف ۱ <code>{_price(p['target1'])}</code>", "",
        "<b>یعنی چه:</b> ولت‌هایی که پیک را خوب نشان می‌دادند دارند خارج می‌شوند. پیک هنوز باز است و استاپ از آن محافظت می‌کند؛ خودتان تصمیم بگیرید زودتر خارج شوید یا نه. رادار ثبت می‌کند این هشدار چند بار درست بوده.",
        token_links(p["chain"], p["token_address"], socials=False), "<i>فقط اطلاعات است، توصیه مالی نیست.</i>")[:4000]


def format_picks_fa(picks: list[dict[str, Any]], record: dict[str, Any], limit: int = 5) -> str:
    lines = ["⭐ <b>پیک‌های رادار</b>", DIVIDER]
    if not picks:
        lines.append("الان پیک بازی نیست: هیچ توکنی با امتیاز کافی از همه دروازه‌های ایمنی عبور نکرده.")
    for p in picks[:limit]:
        cur = f" · اکنون <b>{p['current_return']:+.0%}</b>" if p.get("current_return") is not None else ""
        lines += ["", f"<b>{escape(p.get('symbol') or short(p['token_address']))}</b> {CHAIN_EMOJI.get(p['chain'], '')}<i>{escape(p['chain'])}</i> · امتیاز <b>{p['score']:.0f}</b>{cur}",
                  f"ورود <code>{_price(p['entry_price'])}</code> · 🎯 +{p['target1_pct']:.0%} / +{p['target2_pct']:.0%} · 🛑 {p['stop_pct']:.0%}"]
        lines += [f"• {escape(tr(r))}" for r in p["reasons"][:3]]
        lines.append(f"<code>{escape(p['token_address'])}</code>")
    n = record.get("judged") or 0
    lines += ["", "<b>📈 سابقه عملکرد</b>"]
    if n:
        lines.append(f"{record['wins']} از {n} پیک پیش از استاپ به هدف رسیدند (<b>{record['win_rate']:.0%}</b>) · میانگین {record['avg_realised_return']:+.1%} برای هر پیک پس از هزینه")
        lines += [f"📚 یادگرفته شد: باخت‌ها اغلب '{escape(tr(r))}' داشتند ({c} بار)" for r, c in list((record["model"].get("lessons") or {}).items())[:2]]
    else:
        lines.append("هنوز پیکی قضاوت نشده - هر پیک با کندل‌های واقعی بررسی می‌شود و رادار از نتیجه یاد می‌گیرد.")
    lines.append("<i>آماری است، نه وعده. فقط اطلاعات است، توصیه مالی نیست.</i>")
    return _l(*lines)[:4000]


def format_history_fa(data: dict[str, Any], limit: int = 10) -> str:
    icon = {"win": "✅", "loss": "❌", "open": "⏳", "nodata": "❔"}
    summary = {"target 1 reached": "به هدف ۱ رسید", "target 2 reached": "به هدف ۲ رسید", "stop hit": "استاپ خورد", "time window ended": "بازه زمانی تمام شد", "no price data": "بدون داده قیمت", "open": "باز",
               "not evaluated yet": "هنوز ارزیابی نشده"}
    lines = ["📜 <b>تاریخچه</b> - پیک‌ها و سیگنال‌ها", DIVIDER, f"{data['wins']} برد · {data['losses']} باخت · مجموع {data['total']} مورد"]
    for i in data["items"][:limit]:
        ret = f" {i['return'] * 100:+.0f}٪" if i.get("return") is not None else ""
        kind = "⭐ پیک" if i["kind"] == "pick" else "📡 سیگنال"
        name = escape(str(i.get("symbol") or short(i["token_address"])))
        s = summary.get(i["summary"], re.sub(r"best evaluated horizon:", "بهترین افق ارزیابی‌شده:", i["summary"]))
        lines += ["", f"{icon.get(i['outcome'], '•')} <b>{name}</b> <i>{escape(i['chain'])}</i> · {kind} · {escape(s)}{ret}"]
        if i.get("lesson"):
            lines.append("   📚 " + escape("؛ ".join(tr(x) for x in i["lesson"][:2])))
    lines += ["", "<i>داستان کامل هر پیک را در تب «تاریخچه» داشبورد ببینید. توصیه مالی نیست.</i>"]
    return _l(*lines)[:4000]


HELP_FA = (
    "📖 <b>دستورها</b>\n"
    "/hot — توکن‌های داغ\n/smart — خرید پول هوشمند\n/wallets — کیف پول‌های فعال\n/alerts — هشدارهای اخیر\n"
    "/check &lt;قرارداد&gt; — بررسی ایمنی، هولدرها و اینکه چه کسانی توکن را دارند\n/trades &lt;قرارداد&gt; — خرید و فروش‌های واقعی یک توکن (ساختگی‌ها پنهان)\n"
    "/good [شبکه] — کیف‌هایی که پیش از پامپ وارد و پیش از دامپ خارج می‌شوند\n/picks — توکن‌های پیشنهادی رادار با هدف و استاپ و سابقه عملکرد\n"
    "/history — همه پیک‌ها و سیگنال‌ها و نتیجه هر کدام\n/hype — توکن‌هایی با بیشترین تبلیغ، جستجو و پست‌های دنبال‌شده X\n/app — باز کردن داشبورد کامل داخل تلگرام\n/lang — تغییر زبان / Language\n"
    "/mute · /unmute — قطع یا از سرگیری هشدارها"
)


def format_good_traders_fa(rows: list[dict[str, Any]], limit: int = 8) -> str:
    if not rows:
        return _l("🏆 <b>تریدرهای خوب</b>", "هنوز کیف پولی واجد شرایط نیست. هر کیف پول به ۸ موقعیت بسته، ۵ ورود قضاوت‌شده، ۳ خروج قضاوت‌شده، سود مثبت و امتیاز ≥ ۵۵ نیاز دارد.")
    lines = ["🏆 <b>تریدرهای خوب</b> - پیش از پامپ وارد و پیش از دامپ خارج شده‌اند"]
    for i, r in enumerate(rows[:limit], 1):
        m = r["metrics"]
        pump = f"{m['pre_pump_rate']:.0%} از {m['entries_judged']}" if m.get("pre_pump_rate") is not None else "—"
        dump = f"{m['pre_dump_rate']:.0%} از {m['exits_judged']}" if m.get("pre_dump_rate") is not None else "—"
        lines.append(f"{i}. <code>{escape(r.get('name') or short(r['wallet']))}</code> <i>{escape(r['chain'])}</i> · امتیاز <b>{r['score']:.0f}</b> · {r['positions']} معامله · برد {m['win_rate']:.0%} · پامپ‌های گرفته‌شده {pump} · دامپ‌های دورزده‌شده {dump}")
    lines.append("<i>بر پایه معاملات ذخیره‌شده و قیمت‌های مشاهده‌شده؛ سابقه وعده نیست.</i>")
    return _l(*lines)[:4000]


def format_hype_fa(data: dict[str, Any], limit: int = 8) -> str:
    icon = {"high": "🔥", "medium": "🟠", "low": "🟡", "none": "⚪"}
    level = {"high": "زیاد", "medium": "متوسط", "low": "کم", "none": "هیچ"}
    src = data.get("sources", {})
    lines = ["📣 <b>هایپ توکن‌ها</b>", DIVIDER, "منابع: " + " · ".join(f"{'✅' if src.get(k) else '❌'} {n}" for k, n in (("dexscreener", "DexScreener"), ("gmgn_searches", "جستجوهای GMGN"), ("x_posts", "پست‌های دنبال‌شده X")))]
    if not data["items"]:
        lines.append("هنوز چیزی برای نمایش نیست: worker هنوز یک دور هایپ را کامل نکرده.")
    for i in data["items"][:limit]:
        name = escape(str(i.get("symbol") or short(i["address"])))
        lines += ["", f"{icon.get(i['level'], '•')} <b>{name}</b> {CHAIN_EMOJI.get(i['chain'], '')}<i>{escape(i['chain'])}</i> · هایپ <b>{i['score']:.0f}</b> ({level.get(i['level'], '')})"]
        for e in i["evidence"][:3]:
            e = re.sub(r"DexScreener boost amount (\d+) \(paid promotion, not organic\)", r"مقدار بوست DexScreener: \1 (تبلیغ پولی، نه ارگانیک)", e)
            e = re.sub(r"first seen in the boost feed in the last 3 hours", "در ۳ ساعت گذشته برای اولین بار در فید بوست دیده شد", e)
            e = re.sub(r"#(\d+) in GMGN's hot searches right now", r"رتبه \1 در جستجوهای داغ GMGN همین حالا", e)
            e = re.sub(r"(\d+) tracked X post\(s\): about ([\d,]+) engagement/hour, ([\d,]+) in total", r"\1 پست دنبال‌شده X: حدود \2 تعامل در ساعت، مجموع \3", e)
            e = re.sub(r"links: ", "لینک‌ها: ", e)
            lines.append(f"• {escape(e)}")
        lines.append(f"<code>{escape(i['address'])}</code>")
    lines += ["", "<i>جستجوی X بدون کلید API ممکن نیست، پس هایپ ارگانیک X فقط برای پست‌های دنبال‌شده دیده می‌شود. بوست‌ها تبلیغ پولی‌اند. توصیه مالی نیست.</i>"]
    return _l(*lines)[:4000]


MARKET_LABELS_FA = {"market_cap": "💰 ارزش بازار", "price": "💵 قیمت", "liquidity": "💧 نقدینگی", "volume": "📊 حجم ۲۴ ساعته",
                    "holders": "👥 هولدرها", "5m": "⏱ ۵ دقیقه", "1h": "🕐 ۱ ساعت", "6h": "🕕 ۶ ساعت", "24h": "📅 ۲۴ ساعت"}

ALERT_FA = {
    "GMGN_SMART_MONEY": ("🧠", "خوشه پول هوشمند", "کیف‌هایی که GMGN آن‌ها را پول هوشمند یا KOL می‌داند، نزدیک به هم این توکن را خریده‌اند. خوشه قوی یعنی چند نفر هم‌نظرند - ولی باز هم ممکن است اشتباه کنند."),
    "GMGN_HOT_TOKEN": ("🔥", "توکن داغ", "امتیاز داغی توکن (۰ تا ۱۰۰) از آستانه هشدار شما گذشته: چند منبع مستقل همزمان آن را نشان می‌دهند و امنیتش بررسی شده."),
    "GMGN_WATCHLIST_MOVE": ("⭐", "حرکت در واچ‌لیست", "توکنی که در واچ‌لیست گذاشته‌اید در ۵ دقیقه یا ۱ ساعت گذشته حرکت تندی داشته."),
    "GMGN_WATCH_SIGNAL": ("📡", "سیگنال واچ‌لیست · دامپ ← پامپ", "یک کندل دست‌کم به اندازه آستانه دامپ افتاد و کندل بعدی دست‌کم به اندازه آستانه پامپ بالا رفت. این توصیف اتفاق است، پیش‌بینی حرکت بعدی نیست."),
    "GMGN_TRENDING": ("📈", "ترند", "توکن همین الان در رتبه‌بندی ترند GMGN است."),
    "GMGN_NEW_TOKEN": ("🆕", "توکن جدید", "توکنی تازه روی لانچپد ساخته شده. توکن‌های جدید پرریسک‌ترین‌اند: بیشترشان صفر می‌شوند."),
    "GMGN_NEAR_GRADUATION": ("🎓", "نزدیک فارغ‌التحصیلی", "توکن لانچپد نزدیک پر شدن منحنی و رفتن به استخر واقعی DEX است."),
    "GMGN_HOT_SEARCH": ("🔎", "پرجستجو", "توکن جزو پرجستجوترین‌های GMGN است."),
}

_LEVEL_FA = {"very_strong": "خیلی قوی", "strong": "قوی", "moderate": "متوسط", "weak": "ضعیف"}


def alert_points_fa(alert_type: str, payload: dict[str, Any]) -> list[str]:
    d = payload.get("details") or {}
    if alert_type == "GMGN_SMART_MONEY" and d:
        pts = [f"{d.get('smart_buyers', 0)} کیف پول هوشمند + {d.get('kol_buyers', 0)} KOL خریدند",
               f"در مجموع {money(d.get('buy_usd'))} ظرف {float(d.get('span_minutes') or 0):.0f} دقیقه"]
        if d.get("level"):
            pts.append(f"قدرت خوشه: {_LEVEL_FA.get(str(d['level']), str(d['level']))}")
        return pts
    if alert_type == "GMGN_HOT_TOKEN" and d:
        return [f"امتیاز داغی {float(d.get('heat') or 0):.0f} از ۱۰۰", *[tr(str(r)) for r in (d.get("reasons") or [])[:4]]]
    if alert_type == "GMGN_WATCHLIST_MOVE":
        return [f"{payload.get('symbol') or 'توکن'} در واچ‌لیست شما تند حرکت می‌کند"]
    if alert_type == "GMGN_WATCH_SIGNAL" and payload.get("dump_pct") is not None:
        pts = [f"کندل {payload.get('resolution', '')}: قرمز {float(payload['dump_pct']):+.1f}٪", f"کندل بعدی: سبز {float(payload.get('pump_pct') or 0):+.1f}٪"]
        if payload.get("forming"):
            pts.append("کندل سبز هنوز در حال شکل‌گیری است")
        return pts
    return [tr(x) for x in alert_points(alert_type, payload)]


def format_token_alert_fa(alert_type: str, payload: dict[str, Any]) -> str:
    icon, title, meaning = ALERT_FA.get(alert_type, ("🔔", alert_type.replace("GMGN_", "").replace("_", " "), "رویدادی از منابع داده‌ای که برنامه دنبال می‌کند."))
    symbol, chain, address = payload.get("symbol"), payload.get("chain"), payload.get("address")
    head = f"{icon} <b>{escape(title)}</b>"
    if symbol or address:
        head += f" · <b>{escape(str(symbol or short(address)))}</b>" + (f" <i>{escape(str(chain))}</i>" if chain else "")
    lines = [head, DIVIDER, "📌 <b>چه اتفاقی افتاد</b>", *[f"• {escape(x)}" for x in alert_points_fa(alert_type, payload)]]
    lines += [f"⚠️ {escape(tr(str(w)))}" for w in (payload.get("flags") or [])[:3]]
    market = market_lines(payload.get("market"), MARKET_LABELS_FA, "📊 <b>بازار</b>", social=token_social(chain, address))
    if market:
        lines += ["", *market]
    lines += ["", f"💡 <b>یعنی چه:</b> {escape(meaning)}"]
    if address:
        lines.append(f"🔎 <b>اول بررسی کنید:</b> /check <code>{escape(address)}</code> (امنیت و هولدرها) · /trades · /chart")
        lines += ["", f"<code>{escape(address)}</code>", token_links(chain, address, socials=not market)]
    lines.append("<i>فقط اطلاعات است، توصیه مالی نیست.</i>")
    return _l(*lines)[:4000]


LEVEL_LABELS_FA = ("<b>🧭 این سطوح از کجا آمده‌اند</b>", "🛑 استاپ", "🎯 هدف ۱", "🎯 هدف ۲",
                   "نمودار: {n} کندل ۵ دقیقه‌ای، میانگین دامنه هر کندل (ATR) {atr}٪")
_LEVEL_RX = [(re.compile(a), b) for a, b in [
    (r"^just under the support at ([\d.e+-]+) \(([+\-][\d.]+)%\), half an ATR below it", r"کمی زیر حمایت \1 (\2٪)، به اندازه نصف ATR پایین‌تر"),
    (r"^no support 8-30% below the entry: the stop learned from earlier picks \((\d+)%\)", r"حمایتی ۸ تا ۳۰٪ زیر ورود نیست: استاپ یادگرفته‌شده از پیک‌های قبلی (\1٪)"),
    (r"^([\d.]+)x this token's average candle range \(([\d.]+)%\): a closer stop would be hit by normal noise",
     r"\1 برابر میانگین دامنه کندل این توکن (\2٪): استاپ نزدیک‌تر با نوسان عادی می‌خورد"),
    (r" - capped at (\d+)%", r" - حداکثر \1٪"),
    (r"^learned from how earlier picks moved \((\d+)%\); this token's chart levels are judged alongside",
     r"یادگرفته‌شده از حرکت پیک‌های قبلی (\1٪)؛ سطوح نمودار این توکن هم در کنارش سنجیده می‌شود"),
    (r"^just under the resistance at ([\d.e+-]+): price turned down there (\d+)x in the last 24h", r"کمی زیر مقاومت \1: قیمت در ۲۴ ساعت گذشته \2 بار از آنجا برگشته"),
    (r"^no resistance between \+10% and \+(\d+)%: the target learned from earlier picks \((\d+)%\)", r"مقاومتی بین +۱۰٪ و +\1٪ نیست: هدف یادگرفته‌شده از پیک‌های قبلی (\2٪)"),
    (r"^just under the next resistance at ([\d.e+-]+) \((\d+)x\)", r"کمی زیر مقاومت بعدی \1 (\2 بار)"),
    (r"^the target 2 learned from earlier picks \((\d+)%\): no nearer resistance in the data", r"هدف ۲ یادگرفته‌شده از پیک‌های قبلی (\1٪): مقاومت نزدیک‌تری در داده نیست"),
    (r"^not enough candles to read this token's chart \((\d+)\): the levels learned from earlier picks", r"کندل کافی برای خواندن نمودار این توکن نیست (\1): سطوح یادگرفته‌شده از پیک‌های قبلی"),
]]


def tr_levels(text: str) -> str:
    for rx, rep in _LEVEL_RX:
        text = rx.sub(rep, text)
    return text
