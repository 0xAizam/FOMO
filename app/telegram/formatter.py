"""Message formatting for the Telegram bot (HTML parse mode)."""

from __future__ import annotations

from html import escape
from typing import Any

CHAIN_EMOJI = {"sol": "◎", "bsc": "◆", "base": "▲", "eth": "Ξ", "robinhood": "🪶", "elysium": "✦"}
DEX_CHAINS = {"sol": "solana", "bsc": "bsc", "base": "base", "eth": "ethereum", "robinhood": "robinhood", "elysium": "elysium"}
LEVEL_LABEL = {
    "very_strong": "🟣 VERY STRONG", "strong": "🟢 STRONG", "medium": "🟡 MEDIUM", "weak": "⚪ WEAK",
}


def format_alert(alert_type: str, username: str, score: float | None, confidence: float | None,
                 classification: str | None, rank: int | None) -> str:
    lines = [f"🐋 TRADER ALERT: {alert_type}", "A tracked trader's score or ranking changed.", f"Trader: @{username}"]
    if score is not None:
        lines.append(f"Whale Score: {score:.1f}")
    if confidence is not None:
        lines.append(f"Confidence: {confidence:.0f}")
    if classification:
        lines.append(f"Classification: {classification}")
    if rank is not None:
        lines.append(f"Current Rank: #{rank}")
    return "\n".join(lines)


def money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    sign = "-" if number < 0 else ""
    number = abs(number)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if number >= limit:
            return f"{sign}${number / limit:.1f}{suffix}"
    return f"{sign}${number:,.0f}"


def pct(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{'▲' if number >= 0 else '▼'}{abs(number):.1f}%"


def _f(value: Any) -> float | None:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def price_text(value: Any) -> str:
    """$0.00001234 style: enough significant digits for tiny prices, no scientific notation."""
    v = _f(value)
    if v is None or v <= 0:
        return "—"
    if v >= 1:
        return f"${v:,.4f}".rstrip("0").rstrip(".")
    digits = f"{v:.12f}".split(".")[1]
    zeros = len(digits) - len(digits.lstrip("0"))
    return f"${v:.{zeros + 4}f}"


def move(value: Any) -> str:
    """🟢 +12.3% / 🔴 -4.0% / ⚪ 0.0%."""
    v = _f(value)
    if v is None:
        return "—"
    icon = "🟢" if v > 0.05 else "🔴" if v < -0.05 else "⚪"
    return f"{icon} <b>{v:+.1f}%</b>"


MARKET_KEYS = ("market_cap_usd", "price_usd", "liquidity_usd", "volume_usd", "holders", "change_5m", "change_1h", "change_6h", "change_24h")


def market_of(row: dict[str, Any] | None) -> dict[str, Any]:
    """The market fields of a token row (missing ones left out)."""
    return {k: row[k] for k in MARKET_KEYS if row and row.get(k) is not None}


MARKET_LABELS = {"market_cap": "💰 Market cap", "price": "💵 Price", "liquidity": "💧 Liquidity", "volume": "📊 Volume 24h",
                 "holders": "👥 Holders", "5m": "⏱ 5 min", "1h": "🕐 1 hour", "6h": "🕕 6 hours", "24h": "📅 24 hours"}


def market_lines(m: dict[str, Any] | None, labels: dict[str, str] | None = None, title: str = "📊 <b>MARKET</b>", social: str = "") -> list[str]:
    """One fact per line - market cap, price, liquidity, volume, holders, then each price change on its own line.
    Lines without data are left out; nothing is printed when nothing is known."""
    m = m or {}
    labels = labels or MARKET_LABELS
    out = []
    if _f(m.get("market_cap_usd")):
        out.append(f"{labels['market_cap']}: <b>{money(m['market_cap_usd'])}</b>")
    if _f(m.get("price_usd")):
        out.append(f"{labels['price']}: <code>{price_text(m['price_usd'])}</code>")
    if social and out:
        out.append(social)   # the token's X / website / Telegram sit right under the price
    if _f(m.get("liquidity_usd")):
        out.append(f"{labels['liquidity']}: {money(m['liquidity_usd'])}")
    if _f(m.get("volume_usd")):
        out.append(f"{labels['volume']}: {money(m['volume_usd'])}")
    if m.get("holders"):
        try:
            out.append(f"{labels['holders']}: {int(m['holders']):,}")
        except (TypeError, ValueError):
            pass
    changes = [f"{labels[k]}: {move(m.get('change_' + k))}" for k in ("5m", "1h", "6h", "24h") if _f(m.get("change_" + k)) is not None]
    if out and changes:
        out.append("")
    out += changes
    return [title, *out] if out else []


def social_line(links: dict[str, str] | None, labels: tuple[str, str, str] = ("X", "Website", "Telegram")) -> str:
    """🔗 X · Website · Telegram - only the links the token really lists."""
    links = links or {}
    parts = [f'<a href="{escape(links[k], quote=True)}">{label}</a>' for k, label in zip(("x", "website", "telegram"), labels, strict=True) if links.get(k)]
    return "🔗 " + " · ".join(parts) if parts else ""


def token_social(chain: str | None, address: str | None, extra: dict[str, str] | None = None) -> str:
    """The 🔗 X · Website · Telegram line of a token from the cache (empty when it lists none)."""
    if not address:
        return ""
    from app.services.token_socials import cached

    return social_line({**cached(chain or "sol", address), **(extra or {})})


def token_links(chain: str | None, address: str | None, extra: dict[str, str] | None = None, socials: bool = True) -> str:
    """GMGN / DexScreener links, plus a second line with the token's own X, website and Telegram when they are known
    (the cache of ``token_socials``, or ``extra`` from a report that already carries them)."""
    if not address:
        return ""
    from app.services.token_socials import cached

    chain = chain or "sol"
    gmgn = f"https://gmgn.ai/{chain}/token/{address}"
    dex = f"https://dexscreener.com/{DEX_CHAINS.get(chain, chain)}/{address}"
    line = f'<a href="{escape(gmgn)}">GMGN</a> · <a href="{escape(dex)}">DexScreener</a>'
    extra_line = social_line({**cached(chain, address), **(extra or {})}) if socials else ""
    return line + "\n" + extra_line if extra_line else line


def short(address: str | None) -> str:
    if not address:
        return "—"
    return address if len(address) <= 14 else f"{address[:6]}…{address[-4:]}"


def token_name(row: dict[str, Any]) -> str:
    chain = row.get("chain") or ""
    return f"{CHAIN_EMOJI.get(chain, '')}{escape(str(row.get('symbol') or short(row.get('address'))))}"


def format_hot_token(index: int, row: dict[str, Any]) -> str:
    lines = [
        f"<b>{index}. {token_name(row)}</b>  🔥 <b>{float(row.get('heat') or 0):.0f}</b>  "
        f"<i>{escape(str(row.get('chain') or ''))}</i>",
        *market_lines(row, title="", social=token_social(row.get("chain"), row.get("address"))),
    ]
    lines = [x for x in lines if x != ""]
    sm = row.get("smart_money")
    if sm:
        lines.append(
            f"🧠 {sm.get('smart_buyers', 0)} smart + {sm.get('kol_buyers', 0)} KOL bought "
            f"{money(sm.get('buy_usd'))} [{escape(str(sm.get('level')))}]"
        )
    if row.get("reasons"):
        lines.append("✅ " + escape("; ".join(row["reasons"][:3])))
    if row.get("flags"):
        lines.append("⚠️ " + escape("; ".join(row["flags"][:3])))
    if row.get("address"):
        lines.append(f"<code>{escape(row['address'])}</code>")
        lines.append(token_links(row.get("chain"), row["address"], socials=False))
    return "\n".join(lines)


def format_hot_list(rows: list[dict[str, Any]], title: str = "🔥 Hot tokens", limit: int = 6) -> str:
    if not rows:
        return f"<b>{title}</b>\nNothing yet — the worker has not produced a ranking."
    body = f"\n{DIVIDER}\n".join(format_hot_token(i, row) for i, row in enumerate(rows[:limit], start=1))
    legend = ("\n\n<i>Heat = a 0-100 score that adds up independent signals (trending, smart-money buying, momentum) and subtracts risk flags. "
              "It screens tokens; it is not a buy signal.</i>")
    return f"<b>{title}</b>\n\n{body}{legend}"


def format_smart_token(index: int, row: dict[str, Any]) -> str:
    lines = [
        f"<b>{index}. {token_name(row)}</b>  {LEVEL_LABEL.get(row.get('level'), '')}  "
        f"score {float(row.get('score') or 0):.0f}",
        f"🧠 {row.get('smart_buyers', 0)} smart · 👑 {row.get('kol_buyers', 0)} KOL · "
        f"bought {money(row.get('buy_usd'))} · sold {money(row.get('sell_usd'))} · net {money(row.get('net_usd'))}",
        f"last buy {float(row.get('minutes_since_last_buy') or 0):.0f}m ago · span {float(row.get('span_minutes') or 0):.0f}m",
    ]
    if row.get("flags"):
        lines.append("⚠️ " + escape("; ".join(row["flags"])))
    if row.get("address"):
        lines.append(f"<code>{escape(row['address'])}</code>")
        lines.append(token_links(row.get("chain"), row["address"]))
    return "\n".join(lines)


def format_smart_list(rows: list[dict[str, Any]], limit: int = 6) -> str:
    title = "🧠 Smart money is buying"
    if not rows:
        return f"<b>{title}</b>\nNo smart-money buys in the window yet."
    body = f"\n{DIVIDER}\n".join(format_smart_token(i, row) for i, row in enumerate(rows[:limit], start=1))
    legend = ("\n\n<i>Wallets are the ones GMGN tags as smart money or KOL. The level (weak, medium, strong, very strong) says how many of them bought "
              "close together; it is not a prediction. /trades shows the real buys and sells of a token.</i>")
    return f"<b>{title}</b>\n\n{body}{legend}"


def format_wallets(rows: list[dict[str, Any]], limit: int = 8) -> str:
    if not rows:
        return "<b>👛 Active smart wallets</b>\nNo activity yet."
    lines = ["<b>👛 Most active smart wallets</b>"]
    for row in rows[:limit]:
        name = escape(row.get("name") or short(row.get("wallet")))
        lines.append(
            f"• <code>{escape(short(row.get('wallet')))}</code> {name if row.get('name') else ''} "
            f"({escape(str(row.get('chain')))}) — {row.get('buys', 0)} buys / {row.get('sells', 0)} sells, "
            f"{row.get('tokens', 0)} tokens, bought {money(row.get('buy_usd'))}"
        )
    return "\n".join(lines)


def format_alert_row(alert: Any) -> str:
    payload = alert.payload or {}
    text = payload.get("text") or alert.alert_type
    link = token_links(payload.get("chain"), payload.get("address"))
    return f"• <b>{escape(alert.alert_type.replace('GMGN_', ''))}</b> {escape(str(text))}" + (f"\n  {link}" if link else "")


# alert type -> (icon, plain title, what it means, label of the number in usdValue)
ALERT_INFO: dict[str, tuple[str, str, str, str | None]] = {
    "GMGN_SMART_MONEY": ("🧠", "SMART MONEY CLUSTER",
                         "Wallets that GMGN tags as smart money or KOL bought this token close together. A strong cluster means several of them agree - they can still be wrong.",
                         "Smart-money buying"),
    "GMGN_HOT_TOKEN": ("🔥", "HOT TOKEN",
                       "The token's heat score (0-100) passed your alert threshold: several independent sources are pushing it at the same time, and its security was checked.",
                       "Market cap"),
    "GMGN_WATCHLIST_MOVE": ("⭐", "WATCHLIST MOVE",
                            "A token you pinned to your watchlist moved sharply in price over the last 5 minutes or 1 hour.", "24h volume"),
    "GMGN_WATCH_SIGNAL": ("📡", "WATCH SIGNAL · DUMP → PUMP",
                          "On a token you pinned, one candle fell by at least your dump threshold and the very next candle rose by at least your pump threshold. "
                          "It describes what just happened; it does not predict the next move.", None),
    "GMGN_TRENDING": ("📈", "TRENDING", "The token is in GMGN's trending ranking right now.", "Volume"),
    "GMGN_NEW_TOKEN": ("🆕", "NEW TOKEN", "A token was just created on a launchpad. New tokens are the riskiest kind: most go to zero.", None),
    "GMGN_NEAR_GRADUATION": ("🎓", "NEAR GRADUATION",
                             "A launchpad token is close to filling its bonding curve and moving to a real DEX pool.", None),
    "GMGN_HOT_SEARCH": ("🔎", "HOT SEARCH", "The token is among the most searched on GMGN right now.", None),
}


def alert_points(alert_type: str, payload: dict[str, Any]) -> list[str]:
    """The event as short separate points instead of one long sentence (structured fields first, the stored text as fallback)."""
    d = payload.get("details") or {}
    if alert_type == "GMGN_SMART_MONEY" and d:
        pts = [f"{d.get('smart_buyers', 0)} smart-money wallets + {d.get('kol_buyers', 0)} KOL bought",
               f"together {money(d.get('buy_usd'))} within {float(d.get('span_minutes') or 0):.0f} min"]
        if d.get("level"):
            pts.append(f"cluster strength: {str(d['level']).replace('_', ' ')}")
        return pts
    if alert_type == "GMGN_HOT_TOKEN" and d:
        return [f"heat score {float(d.get('heat') or 0):.0f}/100", *[str(r) for r in (d.get("reasons") or [])[:4]]]
    if alert_type == "GMGN_WATCHLIST_MOVE":
        return [str(payload.get("text") or "watchlist token is moving").split(" · ")[0]]   # the numbers go to the market block
    if alert_type == "GMGN_WATCH_SIGNAL" and payload.get("dump_pct") is not None:
        pts = [f"{payload.get('resolution', '')} candle: red {float(payload['dump_pct']):+.1f}%", f"next candle: green {float(payload.get('pump_pct') or 0):+.1f}%"]
        if payload.get("forming"):
            pts.append("the green candle is still forming")
        return pts
    text = str(payload.get("text") or "-")
    text = text.split(" | risk:")[0]
    head, _, rest = text.partition(" - ")
    parts = [head] + [p for chunk in rest.split(";") for p in chunk.split(" · ")] if rest else [p for p in text.split(" · ")]
    return [p.strip() for p in parts if p.strip()]


def format_token_alert(alert_type: str, payload: dict[str, Any]) -> str:
    """One alert, laid out the same way every time: what it is, what happened, what it means, what to check."""
    icon, title, meaning, value_label = ALERT_INFO.get(
        alert_type, ("🔔", alert_type.replace("GMGN_", "").replace("_", " "), "An event from the data sources the app follows.", "Value"))
    symbol, chain, address = payload.get("symbol"), payload.get("chain"), payload.get("address")
    head = f"{icon} <b>{escape(title)}</b>"
    if symbol or address:
        head += f" · <b>{escape(str(symbol or short(address)))}</b>" + (f" <i>{escape(str(chain))}</i>" if chain else "")
    lines = [head, DIVIDER, "📌 <b>WHAT HAPPENED</b>", *[f"• {escape(x)}" for x in alert_points(alert_type, payload)]]
    warn = payload.get("flags") or []
    lines += [f"⚠️ {escape(str(w))}" for w in warn[:3]]
    market = market_lines(payload.get("market"), social=token_social(chain, address))
    if market:
        lines += ["", *market]
    elif value_label and payload.get("usdValue") is not None:
        lines += ["", f"💵 <b>{value_label}:</b> {money(payload['usdValue'])}"]
    lines += ["", f"💡 <b>What this means:</b> {escape(meaning)}"]
    if address:
        lines.append(f"🔎 <b>Check first:</b> /check <code>{escape(address)}</code> (safety and holders) · /trades (real buys and sells) · /chart")
        lines += ["", f"<code>{escape(address)}</code>", token_links(chain, address, socials=not market)]
    lines.append("<i>Information only, not financial advice.</i>")
    return "\n".join(lines)[:4000]


def _usd(value: Any) -> str:
    return "—" if value is None else money(value)


def format_wallet(profile: dict[str, Any]) -> str:
    """Telegram summary of a wallet profile (the /api/v1/wallets/{address} payload)."""
    wallet = profile["wallet"]
    prov = profile["provider"]
    comp = profile["computed"]["windows"]
    allw, w30 = comp["all"], comp["30d"]
    name = escape(wallet.get("name") or short(wallet["address"]))
    lines = [f"👛 <b>{name}</b> <i>{escape(wallet['chain'])}</i>" + (" ⭐ tracked" if wallet.get("tracked") else "")]
    lines.append(f"<code>{escape(wallet['address'])}</code>")
    if "all" in prov and "gmgn_profits" in prov["all"]:
        a = prov["all"]["gmgn_profits"]
        roi = f" · ROI {a['roi']:.0%}" if a.get("roi") is not None else ""
        lines.append(f"<b>Provider (GMGN, all-time)</b>: total {_usd(a.get('total_profit_usd'))}, realized "
                     f"{_usd(a.get('realized_profit_usd'))}{roi} · {a.get('buys')} buys / {a.get('sells')} sells")
    if "30d" in prov and "gmgn_stats" in prov["30d"]:
        s = prov["30d"]["gmgn_stats"]
        if s.get("win_rate") is not None:
            lines.append(f"30d win rate {float(s['win_rate']):.0%} over {s.get('token_count')} tokens")
    lines.append(
        f"<b>Computed</b> (all stored trades): realized {_usd(allw['realized_pnl_usd'])} · win rate "
        f"{'—' if allw['win_rate'] is None else format(allw['win_rate'], '.0%')} · max drawdown {_usd(allw['max_drawdown_usd'])}"
    )
    lines.append(f"30d: realized {_usd(w30['realized_pnl_usd'])} on {w30['trades_total']} trades · reliability <b>{allw['reliability']}</b>"
                 f" · assessment <b>{escape(allw['assessment'].replace('_', ' '))}</b>")
    un = profile["computed"]["unrealized"]
    if un["pnl_usd"] is not None:
        lines.append(f"Unrealized {_usd(un['pnl_usd'])} on {un['open_positions']} open positions"
                     + ("" if un["complete"] else " (some tokens unpriced)"))
    early = profile.get("early_entries") or {}
    if early.get("score") is not None:
        lines.append(f"🚀 Early Entry Score <b>{early['score']:.0f}</b> ({early['entries_scored']} scored entries, "
                     f"{early['exits_before_dump']} exits before a dump)")
    notes = [n for n in allw.get("warnings", [])][:3]
    if notes:
        lines.append("ℹ️ " + escape(" · ".join(notes)))
    lines.append("<i>PnL is computed from stored trades; sells without a known purchase are excluded.</i>")
    return "\n".join(lines)[:4000]


ORIGIN_LABEL = {"bought": "bought", "received": "received", "pool": "pool/LP", "unknown": "?"}
VERDICT_ICON = {"danger": "🔴", "caution": "🟡", "clear": "🟢"}


def _report_links(report: dict[str, Any]) -> dict[str, str]:
    from app.services.token_socials import from_gmgn_links

    return from_gmgn_links(report.get("links"))


def received_line(m: dict[str, Any]) -> str:
    """Plain-language line about supply that was TRANSFERRED to holders instead of bought by them."""
    pct_received, wallets = m.get("received_pct") or 0, m.get("received_wallets") or 0
    if not wallets:
        return "📥 <b>Received, not bought:</b> none of the top holders got their tokens by transfer."
    top = ", ".join(
        f"<code>{escape(short(r['address']))}</code> {r['pct']:.1%}" + (f" (from <code>{escape(short(r['received_from']))}</code>)" if r.get("received_from") else "")
        for r in (m.get("received_top") or [])[:3]
    )
    return (f"📥 <b>Received, not bought:</b> <b>{pct_received:.1%}</b> of the supply sits in {wallets} wallet{'s' if wallets != 1 else ''} that got "
            f"their tokens by transfer and never bought them on the market" + (f" - biggest: {top}" if top else "") + ".")


CALLBACK_MAX = 64   # Telegram's limit for callback_data (bytes)
TIMEFRAMES = ("5m", "15m", "1h")


def callback_data(action: str, chain: str, address: str) -> str | None:
    data = f"t:{action}:{chain}:{address}"
    return data if len(data.encode()) <= CALLBACK_MAX else None


def token_buttons(chain: str | None, address: str | None):
    """Buttons under a message about ONE token: Check, Holders, Trades and the chart timeframes. None when there is no token."""
    if not chain or not address:
        return None
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    def button(text: str, action: str):
        data = callback_data(action, chain, address)
        return InlineKeyboardButton(text=text, callback_data=data) if data else None

    rows = [
        [button("🔍 Check", "chk"), button("👥 Holders", "hol"), button("🧾 Trades", "trd")],
        [button(f"📈 {tf}", f"c{tf}") for tf in TIMEFRAMES],
    ]
    rows = [[b for b in row if b] for row in rows]
    rows = [row for row in rows if row]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def list_buttons(rows: list[dict[str, Any]], limit: int = 6):
    """One row of buttons per token for list messages (/hot, /smart): Check, Holders, Trades, Chart menu."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    keyboard = []
    for row in rows[:limit]:
        chain, address = row.get("chain"), row.get("address")
        if not chain or not address:
            continue
        label = str(row.get("symbol") or short(address))[:10]
        entries = [("🔍 " + label, "chk"), ("👥", "hol"), ("🧾", "trd"), ("📈", "cm")]
        buttons = [InlineKeyboardButton(text=t, callback_data=d) for t, a in entries if (d := callback_data(a, chain, address))]
        if buttons:
            keyboard.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None


def timeframe_buttons(chain: str, address: str):
    """Shown after the chart button of a list row: pick the timeframe."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    buttons = [InlineKeyboardButton(text=f"📈 {tf}", callback_data=d) for tf in TIMEFRAMES if (d := callback_data(f"c{tf}", chain, address))]
    return InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None


def format_holders(report: dict[str, Any], limit: int = 15) -> str:
    """The holder view behind the Holders button: who holds the token and how each wallet got it."""
    chain = report.get("chain")
    name = escape(str(report.get("symbol") or report.get("name") or short(report.get("address"))))
    count = report.get("holder_count")
    lines = [f"👥 <b>Holders · {name}</b> <i>{escape(str(chain))}</i> — {count if count is not None else '—'} holders in total"]
    holders = report.get("holders")
    if not holders:
        lines.append("ℹ️ GMGN returned no holder list for this token" + (f" ({escape(str(report['holders_error']))})" if report.get("holders_error") else "") + ".")
    else:
        m = holders["metrics"]
        lines.append(received_line(m))
        lines.append(f"Top 10 hold <b>{m['top10_pct']:.0%}</b> · bought on the market {m['bought_pct']:.0%} · bundlers {m['bundler_pct']:.0%} · "
                     f"creator/dev {m['dev_pct']:.0%} · snipers {m['sniper_pct']:.0%} · biggest linked cluster {m['largest_cluster_pct']:.0%} "
                     f"({m['largest_cluster_wallets']} wallets)")
        lines.append(f"Risk score <b>{holders['risk']['score']}/100</b> ({holders['risk']['level']}) - top 100 holders only.")
        lines.append("<b>Biggest holders</b> (pools / LP excluded):")
        for node in [n for n in holders["nodes"] if "pool" not in n["roles"]][:limit]:
            origin = ORIGIN_LABEL.get(node["origin"], node["origin"])
            if node["origin"] == "received" and node.get("received_from"):
                origin += f" from <code>{escape(short(node['received_from']))}</code>"
            roles = f" [{escape(','.join(node['roles']))}]" if node["roles"] else ""
            cluster = f" ◆{node['cluster']}" if node.get("cluster") else ""
            lines.append(f"{node['rank']}. <code>{escape(short(node['address']))}</code> {node['pct']:.1%} — {origin}{roles}{cluster}")
        for c in holders.get("clusters", [])[:3]:
            lines.append(f"◆{c['id']}: {c['wallets']} linked wallets hold {c['pct']:.1%}")
    if report.get("address"):
        lines.append(token_links(chain, report["address"], _report_links(report)))
    return "\n".join(lines)[:4000]


DIVIDER = "━━━━━━━━━━━━━━━━━━"
FACTOR_TEXT = {
    "breadth": "How many independent smart wallets", "volume": "Smart-money money in", "consensus": "Smart-money agreement", "good_traders": "Good-trader wallets", "net_buying": "Net buying", "liquidity": "Liquidity",
    "risk": "Risk checks", "holders": "Holder structure", "history": "Our own price/liquidity history", "momentum": "Entry timing",
}


def _bar(value: float, width: int = 10) -> str:
    filled = max(0, min(width, round(value / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def _price(value: Any) -> str:
    try:
        return f"{float(value):.8g}"
    except (TypeError, ValueError):
        return "—"


def pick_why(f: dict[str, Any]) -> list[str]:
    """Plain-language reasons this token qualified, each one backed by a number that was stored with the pick."""
    out = []
    if f.get("independent_buyers"):
        out.append(f"🧠 <b>{f['independent_buyers']} independent smart-money wallets</b> bought it (consensus {escape(str(f.get('consensus_level') or '?'))}, "
                   f"score {_n(f.get('consensus_score'))}/100). Linked wallets count once, so this is real agreement, not one operator.")
    if f.get("good_trader_buyers"):
        out.append(f"🏆 <b>{f['good_trader_buyers']} wallet(s) from our good-trader database</b> are in it: wallets that historically entered before pumps and left before dumps.")
    elif f.get("good_trader_buyers") == 0:
        out.append("🏆 No good-trader-database wallet is in it yet (the call rests on the other evidence).")
    if f.get("buy_usd"):
        out.append(f"💵 Smart money <b>net {money(f.get('net_usd'))}</b> in the last 24h (bought {money(f.get('buy_usd'))}, sold {money(f.get('sell_usd'))}): money is flowing in, not out.")
    if f.get("liquidity_usd"):
        out.append(f"💧 Liquidity <b>{money(f['liquidity_usd'])}</b>" + (f", market cap {money(f['market_cap_usd'])}" if f.get("market_cap_usd") else "")
                   + (f", {int(f['holders']):,} holders" if f.get("holders") else "") + " - enough depth to enter and leave a small position.")
    if f.get("change_1h") is not None:
        c = float(f["change_1h"])
        out.append(f"⏱ Price {c:+.0f}% in 1h - " + ("<b>still early</b>, not a vertical chase." if c < 40 else "already moving; a late entry is riskier."))
    parts = []
    if f.get("top10_holder_rate") is not None:
        parts.append(f"top-10 hold {float(f['top10_holder_rate']) * 100:.0f}%")
    if f.get("bundler_rate") is not None:
        parts.append(f"bundlers {float(f['bundler_rate']) * 100:.0f}%")
    if f.get("sniper_count") is not None:
        parts.append(f"{int(f['sniper_count'])} snipers")
    if parts:
        out.append("👥 Holders: " + ", ".join(parts) + ".")
    if f.get("risk_score") is not None:
        out.append(f"🛡 Risk engine score <b>{_n(f['risk_score'])}</b> ({escape(str(f.get('risk_level') or 'n/a'))}); no honeypot, wash-trading or blocked flag.")
    else:
        out.append("🛡 No honeypot, wash-trading or blocked flag; the full risk engine could not be read for this pick.")
    if (f.get("history_snapshots") or 0) >= 3:
        out.append(f"📈 Our own snapshots ({f['history_snapshots']}): " + ("liquidity stable, no pool pull." if f.get("liquidity_trend_ok") else "liquidity not confirmed stable."))
    return out


def _n(value: Any) -> str:
    try:
        return f"{float(value):.0f}"
    except (TypeError, ValueError):
        return "—"


def level_lines(ev: dict[str, Any] | None, tr=lambda x: x, labels: tuple[str, ...] = (
        "<b>🧭 WHY THESE LEVELS</b>", "🛑 Stop", "🎯 Target 1", "🎯 Target 2", "Chart: {n} five-minute candles, average range (ATR) {atr}% per candle")) -> list[str]:
    """Where each level came from (support, resistance, volatility) - empty for picks made before levels carried evidence."""
    if not ev:
        return []
    out = [labels[0]]
    if ev.get("method") == "chart":
        out.append("<i>" + escape(labels[4].format(n=ev.get("candles"), atr=ev.get("atr_pct"))) + "</i>")
    out += [f"{labels[1]}: {escape(tr(str(ev.get('stop', ''))))}", f"{labels[2]}: {escape(tr(str(ev.get('target1', ''))))}",
            f"{labels[3]}: {escape(tr(str(ev.get('target2', ''))))}", ""]
    return out


def format_pick_message(p: dict[str, Any], f: dict[str, Any] | None = None) -> str:
    """A new pick: the plan (entry, targets, stop), why it qualifies with the numbers, what is unknown, and how to treat it."""
    f = f or {}
    e = p["entry_price"]
    rr = abs(p["target1_pct"] / p["stop_pct"]) if p.get("stop_pct") else None
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    lines = [f"⭐ <b>RADAR PICK</b> · <b>{name}</b> {CHAIN_EMOJI.get(p['chain'], '')}<i>{escape(p['chain'])}</i>", DIVIDER,
             f"<b>Score {p['score']:.0f}/100</b>  {_bar(p['score'])}", "",
             "<b>📍 THE PLAN</b>", f"Entry ≈ <code>{_price(e)}</code>", *[x for x in [token_social(p["chain"], p["token_address"])] if x],
             f"🎯 Target 1  <code>{_price(p['target1'])}</code>  <b>+{p['target1_pct'] * 100:.0f}%</b>",
             f"🎯 Target 2  <code>{_price(p['target2'])}</code>  <b>+{p['target2_pct'] * 100:.0f}%</b>",
             f"🛑 Stop  <code>{_price(p['stop'])}</code>  <b>{p['stop_pct'] * 100:.0f}%</b>",
             f"⏳ Valid {p['horizon_hours']}h" + (f" · reward/risk ≈ {rr:.1f}" if rr else ""), "",
             *level_lines(f.get("levels")),
             *market_lines({"market_cap_usd": f.get("market_cap_usd"), "liquidity_usd": f.get("liquidity_usd"), "holders": f.get("holders"),
                            "change_5m": f.get("change_5m"), "change_1h": f.get("change_1h")}, title="<b>📊 MARKET AT ENTRY</b>"), "",
             "<b>✅ WHY IT QUALIFIES</b>", *pick_why(f), ""]
    if p.get("contributions"):
        lines.append("<b>📊 HOW THE SCORE WAS BUILT</b>")
        for c in p["contributions"]:
            lines.append(f"<code>{_bar(c['strength'] * 100, 5)}</code> {escape(FACTOR_TEXT.get(c['factor'], c['factor']))} {c['points']:.0f}/{c['max_points']:.0f}")
    missing = [FACTOR_TEXT.get(n, n) for n in (f.get("_missing") or [])]
    warn = []
    if missing:
        warn.append("no data for: " + ", ".join(missing) + " (the score is discounted for this)")
    if (f.get("liquidity_usd") or 0) < 50_000:
        warn.append("liquidity is modest: slippage can be large")
    if (f.get("change_1h") or 0) >= 40:
        warn.append("price already moved strongly in the last hour")
    lines += ["", "<b>⚠️ KEEP IN MIND</b>", *[f"• {escape(w)}" for w in warn],
              "• The stop is the exit plan: if price touches it, the idea was wrong.",
              "• Targets are statistical, learned from earlier picks - not a promise.",
              f"• Model v{p.get('model_version', 0)}: the radar checks this pick with real candles and reports the result here.", "",
              f"<code>{escape(p['token_address'])}</code>", token_links(p["chain"], p["token_address"], socials=False), "<i>Information only, not financial advice. Check it yourself.</i>"]
    return "\n".join(lines)[:4000]


def format_pick_result(p: dict[str, Any]) -> str:
    label = {"target1": ("✅", "Target 1 reached"), "target2": ("🚀", "Target 2 reached"), "stopped": ("❌", "Stop hit"), "expired": ("⏱", "Time window ended"),
             "nodata": ("❔", "No candle data")}
    icon, text = label.get(p.get("result"), ("📋", "Closed"))
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    lines = [f"{icon} <b>PICK RESULT</b> · <b>{name}</b> <i>{escape(p['chain'])}</i>", DIVIDER, f"<b>{text}</b>", f"Entry <code>{_price(p['entry_price'])}</code>"]
    if p.get("realised_return") is not None:
        lines.append(f"Result if the plan was followed exactly: <b>{p['realised_return'] * 100:+.1f}%</b> (after a 3% cost)")
    if p.get("max_price"):
        lines.append(f"Highest {_price(p['max_price'])} ({(p['max_price'] / p['entry_price'] - 1) * 100:+.0f}%) · lowest {_price(p['min_price'])} ({(p['min_price'] / p['entry_price'] - 1) * 100:+.0f}%)")
    story = p.get("story") or {}
    if story:
        lines += ["", "<b>🔍 WHAT HAPPENED</b>", *[f"• {escape(x)}" for x in story.get("what_happened", [])],
                  "", "<b>📡 AFTER THE ENTRY</b>", *[f"• {escape(x)}" for x in story.get("after_entry", [])],
                  "", "<b>🧾 AT THE ENTRY</b>", *[f"• {escape(x)}" for x in story.get("at_entry", [])]]
    if p.get("lesson"):
        lines += ["", "<b>📚 WHAT THE RADAR LEARNS</b>", *[f"• {escape(x)}" for x in p["lesson"]]]
    lines += ["", "<i>Every result, good or bad, adjusts how much the radar trusts each kind of evidence.</i>"]
    return "\n".join(lines)[:4000]


def format_hype(data: dict[str, Any], limit: int = 8) -> str:
    """The most hyped tokens and what each source says (paid promotion is labelled as such)."""
    icon = {"high": "🔥", "medium": "🟠", "low": "🟡", "none": "⚪"}
    lines = ["📣 <b>TOKEN HYPE</b>", DIVIDER]
    src = data.get("sources", {})
    lines.append("Sources: " + " · ".join(f"{'✅' if src.get(k) else '❌'} {n}" for k, n in (("dexscreener", "DexScreener"), ("gmgn_searches", "GMGN searches"), ("x_posts", "followed X posts"))))
    if not data["items"]:
        lines.append("Nothing to show yet: the worker has not completed a hype pass.")
    for i in data["items"][:limit]:
        name = escape(str(i.get("symbol") or short(i["address"])))
        lines += ["", f"{icon.get(i['level'], '•')} <b>{name}</b> {CHAIN_EMOJI.get(i['chain'], '')}<i>{escape(i['chain'])}</i> · hype <b>{i['score']:.0f}</b> ({i['level']})"]
        lines += [f"• {escape(e)}" for e in i["evidence"][:3]]
        lines.append(f"<code>{escape(i['address'])}</code>")
    lines += ["", "<i>X search cannot be read without an X API key, so organic X buzz is seen only for followed posts. Boosts are paid promotion. Not financial advice.</i>"]
    return "\n".join(lines)[:4000]


def format_history(data: dict[str, Any], limit: int = 10) -> str:
    """The latest picks and signals with how each one ended."""
    icon = {"win": "✅", "loss": "❌", "open": "⏳", "nodata": "❔"}
    lines = ["📜 <b>HISTORY</b> - picks and signals", DIVIDER,
             f"{data['wins']} wins · {data['losses']} losses · {data['total']} entries in total"]
    for i in data["items"][:limit]:
        ret = f" {i['return'] * 100:+.0f}%" if i.get("return") is not None else ""
        kind = "⭐ pick" if i["kind"] == "pick" else "📡 signal"
        name = escape(str(i.get("symbol") or short(i["token_address"])))
        lines += ["", f"{icon.get(i['outcome'], '•')} <b>{name}</b> <i>{escape(i['chain'])}</i> · {kind} · {escape(i['summary'])}{ret}"]
        if i.get("lesson"):
            lines.append(f"   📚 {escape('; '.join(i['lesson'][:2]))}")
    lines += ["", "<i>Open a pick's full story in the dashboard (History tab). Not financial advice.</i>"]
    return "\n".join(lines)[:4000]


def format_smart_exit(p: dict[str, Any]) -> str:
    """Warning: several smart-money wallets are selling the token of a pick that is still open."""
    x = (p.get("features") or {}).get("smart_exit") or {}
    name = escape(str(p.get("symbol") or short(p["token_address"])))
    return "\n".join([
        f"⚠️ <b>SMART MONEY IS SELLING</b> · <b>{name}</b> <i>{escape(p['chain'])}</i>", DIVIDER,
        f"{x.get('wallets', '?')} smart-money wallets sold about {money(x.get('sold_usd'))} after this pick was made.",
        f"Entry <code>{_price(p['entry_price'])}</code> · stop <code>{_price(p['stop'])}</code> · target 1 <code>{_price(p['target1'])}</code>",
        "", "<b>What this means:</b> the wallets that made the pick look good are leaving. The pick is still open and the stop still protects it; "
        "decide yourself whether to leave early. The radar records how often this warning was right.",
        token_links(p["chain"], p["token_address"], socials=False), "<i>Information only, not financial advice.</i>"])[:4000]


def format_picks(picks: list[dict[str, Any]], record: dict[str, Any], limit: int = 5) -> str:
    """The open picks (compact) and the radar's track record."""
    lines = ["⭐ <b>RADAR PICKS</b>", DIVIDER]
    if not picks:
        lines.append("No open pick right now: nothing passed every safety gate with a high enough score.")
    for p in picks[:limit]:
        cur = f" · now <b>{p['current_return']:+.0%}</b>" if p.get("current_return") is not None else ""
        lines += ["", f"<b>{escape(p.get('symbol') or short(p['token_address']))}</b> {CHAIN_EMOJI.get(p['chain'], '')}<i>{escape(p['chain'])}</i> · score <b>{p['score']:.0f}</b>{cur}",
                  f"Entry <code>{_price(p['entry_price'])}</code> · 🎯 +{p['target1_pct']:.0%} / +{p['target2_pct']:.0%} · 🛑 {p['stop_pct']:.0%}"]
        for r in p["reasons"][:3]:
            lines.append(f"• {escape(r)}")
        lines.append(f"<code>{escape(p['token_address'])}</code>")
    n = record.get("judged") or 0
    lines += ["", "<b>📈 TRACK RECORD</b>"]
    if n:
        lines.append(f"{record['wins']}/{n} picks reached a target before the stop (<b>{record['win_rate']:.0%}</b>) · average {record['avg_realised_return']:+.1%} per pick after costs")
        for reason, count in list((record["model"].get("lessons") or {}).items())[:2]:
            lines.append(f"📚 Learned: losses often had '{escape(reason)}' ({count}×)")
    else:
        lines.append("No pick has been judged yet - each one is checked against real candles and the radar learns from the result.")
    lines.append("<i>Statistical, not a promise. Information only, not financial advice.</i>")
    return "\n".join(lines)[:4000]


def format_good_traders(rows: list[dict[str, Any]], limit: int = 8) -> str:
    """Wallets that tend to enter before pumps and exit before dumps (from the good-trader database)."""
    if not rows:
        return ("🏆 <b>Good traders</b>\nNo wallet qualifies yet. A wallet needs 8 closed positions, 5 judged entries, 3 judged exits, a positive PnL "
                "and a score of at least 55 - the database fills as wallets are synced.")
    lines = ["🏆 <b>Good traders</b> - they entered before pumps and exited before dumps"]
    for i, r in enumerate(rows[:limit], 1):
        m = r["metrics"]
        pump = f"{m['pre_pump_rate']:.0%} of {m['entries_judged']}" if m.get("pre_pump_rate") is not None else "n/a"
        dump = f"{m['pre_dump_rate']:.0%} of {m['exits_judged']}" if m.get("pre_dump_rate") is not None else "n/a"
        lines.append(f"{i}. <code>{escape(r.get('name') or short(r['wallet']))}</code> <i>{escape(r['chain'])}</i> · score <b>{r['score']:.0f}</b> · "
                     f"{r['positions']} trades · win {m['win_rate']:.0%} · pumps caught {pump} · dumps avoided {dump}")
    lines.append("<i>Based on stored trades and observed prices; a record is not a promise. Open a wallet with /wallet &lt;address&gt;.</i>")
    return "\n".join(lines)[:4000]


REASON_TEXT = {
    "wash_trader": "wash-trader wallets", "round_trip": "same-wallet buy+sell within 2 min", "price_outlier": "price outliers",
    "missing_data": "empty rows", "duplicate": "duplicates", "dust": "too small",
}


def format_trades(symbol: str | None, chain: str | None, address: str, rows: list[dict[str, Any]], summary: dict[str, Any], limit: int = 8) -> str:
    """The latest REAL buys / sells of a token, with what was hidden and why."""
    name = escape(str(symbol or short(address)))
    lines = [f"🧾 <b>Real trades · {name}</b> <i>{escape(str(chain))}</i>",
             f"<b>{summary['real_trades']}</b> real trades by smart-money / KOL wallets: 🟢 {summary['buys']} buys ({money(summary['buy_usd'])}) · "
             f"🔴 {summary['sells']} sells ({money(summary['sell_usd'])}) · net <b>{money(summary['net_usd'])}</b> · "
             f"{summary['unique_buyers']} buyers / {summary['unique_sellers']} sellers"]
    if summary["hidden_trades"]:
        reasons = ", ".join(f"{n} {REASON_TEXT.get(k, k)}" for k, n in summary["hidden_by_reason"].items())
        lines.append(f"🚫 {summary['hidden_trades']} fake or meaningless trades hidden: {escape(reasons)}")
    if not rows:
        lines.append("No real trades above the minimum size yet.")
    for t in rows[:limit]:
        who = escape(str(t.get("wallet_name") or short(t["wallet"])))
        close = " · closed the whole position" if t.get("closes_position") else ""
        lines.append(f"{'🟢 BUY ' if t['side'] == 'buy' else '🔴 SELL'} {money(t.get('usd'))} · {who}{close}")
    lines.append("<i>Only trades by wallets GMGN tags as smart money / KOL are recorded - not every trade of the token.</i>")
    lines.append(token_links(chain, address))
    return "\n".join(lines)[:4000]


def format_inspection(report: dict[str, Any]) -> str:
    verdict = report["verdict"]
    chain = report.get("chain")
    name = escape(str(report.get("symbol") or report.get("name") or short(report.get("address"))))
    lines = [
        f"{VERDICT_ICON.get(verdict['level'], '')} <b>{name}</b> <i>{escape(str(chain))}</i>",
        f"<b>{escape(verdict['label'])}</b>", DIVIDER,
        *market_lines({"market_cap_usd": report.get("market_cap_usd"), "price_usd": report.get("price_usd"), "liquidity_usd": report.get("liquidity_usd"),
                       "volume_usd": report.get("volume_24h_usd"), "holders": report.get("holder_count"),
                       "change_5m": (report.get("change") or {}).get("5m"), "change_1h": (report.get("change") or {}).get("1h")},
                      social=token_social(chain, report.get("address"), _report_links(report))),
        "",
    ]
    if verdict["reasons"]:
        lines += ["⚠️ <b>WATCH OUT</b>", *[f"• {escape(r)}" for r in verdict["reasons"][:5]]]
    sec = report.get("security") or {}
    if sec:
        lines.append("🔐 " + escape(", ".join(f"{k}={v}" for k, v in list(sec.items())[:6])))
    holders = report.get("holders")
    if holders:
        m = holders["metrics"]
        lines.append(
            f"🫧 Bubblemap risk <b>{holders['risk']['score']}/100</b> ({holders['risk']['level']}): "
            f"top10 {m['top10_pct']:.0%} · bundlers {m['bundler_pct']:.0%} · received {m['received_pct']:.0%} · "
            f"bought {m['bought_pct']:.0%} · biggest linked cluster {m['largest_cluster_pct']:.0%} "
            f"({m['largest_cluster_wallets']} wallets)"
        )
        for reason in holders["risk"]["reasons"][:4]:
            lines.append("  " + escape(reason))
        lines.append(received_line(m))
        lines.append("<b>Top holders</b>")
        for node in [n for n in holders["nodes"] if "pool" not in n["roles"]][:6]:
            origin = ORIGIN_LABEL.get(node["origin"], node["origin"])
            if node["origin"] == "received" and node.get("received_from"):
                origin += f" from <code>{escape(short(node['received_from']))}</code>"
            roles = f" [{escape(','.join(node['roles']))}]" if node["roles"] else ""
            lines.append(f"{node['rank']}. <code>{escape(short(node['address']))}</code> {node['pct']:.1%} — {origin}{roles}")
    if report.get("address"):
        lines.append(f"<code>{escape(report['address'])}</code>")
        lines.append(token_links(chain, report["address"], socials=False))
    return "\n".join(lines)[:4000]


def format_signal_alert(s: dict[str, Any]) -> str:
    """Telegram text for a stored consensus signal (the /api/v1/signals payload)."""
    name = escape(str(s.get("token_symbol") or short(s.get("token_address"))))
    entry = s.get("entry_price")
    lines = [
        f"📡 <b>CONSENSUS SIGNAL</b> · <b>{name}</b> <i>{escape(str(s.get('chain')))}</i>", DIVIDER,
        f"📶 Level: <b>{escape(str(s.get('level', '')).replace('_', ' '))}</b>",
        f"🎯 Score: <b>{float(s.get('score', 0)):.0f}/100</b>",
        f"🧠 Independent smart wallets: <b>{s.get('independent_buyers')}</b>",
    ]
    reasons = [str(r) for r in (s.get("reasons") or [])][:4]
    lines += [f"• {escape(r)}" for r in reasons]
    market = market_lines({"market_cap_usd": s.get("market_cap_usd"), "price_usd": entry, "liquidity_usd": s.get("liquidity_usd")},
                          social=token_social(s.get("chain"), s.get("token_address")))
    lines += ["", *market] if market else ["", "💵 Reference price: unknown"]
    lines.append("")
    lines.append("<b>What this means:</b> several smart wallets that do NOT share a funder bought this token and the combined score reached your threshold. "
                 "It is a consensus, not a prediction.")
    lines.append(f"<b>Check first:</b> /check <code>{escape(str(s.get('token_address')))}</code> · /trades")
    lines.append(token_links(s.get("chain"), s.get("token_address"), socials=not market))
    lines.append("<i>Information only, not financial advice.</i>")
    return "\n".join(lines)[:4000]


def format_early_entry_alert(e: dict[str, Any]) -> str:
    name = escape(str(e.get("token_symbol") or short(e.get("token_address"))))
    delay = e.get("delay_seconds")
    when = "—" if delay is None else (f"{delay / 60:.0f} min" if delay < 7200 else f"{delay / 3600:.1f} h")
    return "\n".join([
        f"🚀 <b>EARLY ENTRY</b> · <b>{name}</b> <i>{escape(str(e.get('chain')))}</i>", DIVIDER,
        f"👛 Wallet: <code>{escape(short(e.get('wallet')))}</code>",
        f"⏱ Bought: {when} after the token was created",
        f"🎯 Early-entry score: <b>{float(e.get('score') or 0):.0f}</b>",
        *([""] + market_lines({"market_cap_usd": e.get("market_cap_usd"), "price_usd": e.get("entry_price"), "liquidity_usd": e.get("liquidity_usd")},
                                 social=token_social(e.get("chain"), e.get("token_address")))
          if e.get("market_cap_usd") or e.get("entry_price") else []),
        "",
        "<b>What this means:</b> a wallet with a record of early buys bought this young token shortly after it was created. Early wallets are often wrong too.",
        token_links(e.get("chain"), e.get("token_address"), socials=not (e.get("market_cap_usd") or e.get("entry_price"))),
    ])[:4000]
