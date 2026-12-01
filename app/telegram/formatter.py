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


def token_links(chain: str | None, address: str | None) -> str:
    if not address:
        return ""
    chain = chain or "sol"
    gmgn = f"https://gmgn.ai/{chain}/token/{address}"
    dex = f"https://dexscreener.com/{DEX_CHAINS.get(chain, chain)}/{address}"
    return f'<a href="{escape(gmgn)}">GMGN</a> · <a href="{escape(dex)}">DexScreener</a>'


def short(address: str | None) -> str:
    if not address:
        return "—"
    return address if len(address) <= 14 else f"{address[:6]}…{address[-4:]}"


def token_name(row: dict[str, Any]) -> str:
    chain = row.get("chain") or ""
    return f"{CHAIN_EMOJI.get(chain, '')}{escape(str(row.get('symbol') or short(row.get('address'))))}"


def format_hot_token(index: int, row: dict[str, Any]) -> str:
    lines = [
        f"<b>{index}. {token_name(row)}</b>  🔥 {float(row.get('heat') or 0):.0f}  "
        f"<i>{escape(str(row.get('chain') or ''))}</i>",
        f"MC {money(row.get('market_cap_usd'))} · Liq {money(row.get('liquidity_usd'))} · "
        f"Vol {money(row.get('volume_usd'))}",
        f"5m {pct(row.get('change_5m'))} · 1h {pct(row.get('change_1h'))}",
    ]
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
        lines.append(token_links(row.get("chain"), row["address"]))
    return "\n".join(lines)


def format_hot_list(rows: list[dict[str, Any]], title: str = "🔥 Hot tokens", limit: int = 6) -> str:
    if not rows:
        return f"<b>{title}</b>\nNothing yet — the worker has not produced a ranking."
    body = "\n\n".join(format_hot_token(i, row) for i, row in enumerate(rows[:limit], start=1))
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
    body = "\n\n".join(format_smart_token(i, row) for i, row in enumerate(rows[:limit], start=1))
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


def format_token_alert(alert_type: str, payload: dict[str, Any]) -> str:
    """One alert, laid out the same way every time: what it is, what happened, what it means, what to check."""
    icon, title, meaning, value_label = ALERT_INFO.get(
        alert_type, ("🔔", alert_type.replace("GMGN_", "").replace("_", " "), "An event from the data sources the app follows.", "Value"))
    symbol, chain, address = payload.get("symbol"), payload.get("chain"), payload.get("address")
    head = f"{icon} <b>{escape(title)}</b>"
    if symbol or address:
        head += f" · <b>{escape(str(symbol or short(address)))}</b>" + (f" <i>{escape(str(chain))}</i>" if chain else "")
    lines = [head, f"<b>What happened:</b> {escape(str(payload.get('text') or '-'))}"]
    if value_label and payload.get("usdValue") is not None:
        lines.append(f"<b>{value_label}:</b> {money(payload['usdValue'])}")
    lines.append(f"<b>What this means:</b> {escape(meaning)}")
    if address:
        lines.append(f"<b>Check first:</b> /check <code>{escape(address)}</code> (safety and holders) · /trades (real buys and sells) · /chart")
        lines.append(f"<code>{escape(address)}</code>")
        lines.append(token_links(chain, address))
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
        lines.append(token_links(chain, report["address"]))
    return "\n".join(lines)[:4000]


def format_picks(picks: list[dict[str, Any]], record: dict[str, Any], limit: int = 6) -> str:
    """The radar's open picks with entry / targets / stop, plus how its past picks did."""
    lines = ["⭐ <b>Radar picks</b> - tokens where several kinds of evidence line up"]
    if not picks:
        lines.append("No open pick right now: nothing passed every safety gate with a high enough score.")
    for p in picks[:limit]:
        cur = f" · now {p['current_return']:+.0%}" if p.get("current_return") is not None else ""
        lines.append(f"\n<b>{escape(p.get('symbol') or short(p['token_address']))}</b> <i>{escape(p['chain'])}</i> · score <b>{p['score']:.0f}</b>{cur}\n"
                     f"entry {p['entry_price']:.8g} · 🎯 {p['target1']:.8g} (+{p['target1_pct']:.0%}) / {p['target2']:.8g} (+{p['target2_pct']:.0%}) · "
                     f"🛑 {p['stop']:.8g} ({p['stop_pct']:.0%})\n<code>{escape(p['token_address'])}</code>")
        for r in p["reasons"][:3]:
            lines.append(f"• {escape(r)}")
    n = record.get("judged") or 0
    if n:
        lines.append(f"\n📈 Track record: {record['wins']}/{n} picks reached a target before the stop ({record['win_rate']:.0%}); "
                     f"average {record['avg_realised_return']:+.1%} per pick after costs.")
        for reason, count in list((record["model"].get("lessons") or {}).items())[:2]:
            lines.append(f"📚 Learned: losses often had '{escape(reason)}' ({count}×)")
    else:
        lines.append("\n📈 No pick has been judged yet - the radar checks each one against real candles and learns from the result.")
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
        f"{VERDICT_ICON.get(verdict['level'], '')} <b>{name}</b> <i>{escape(str(chain))}</i> — {escape(verdict['label'])}",
        f"Price {report.get('price_usd') and f'${report['price_usd']:.6g}' or '—'} · MC {money(report.get('market_cap_usd'))} · "
        f"Liq {money(report.get('liquidity_usd'))} · Vol24h {money(report.get('volume_24h_usd'))}",
        f"👥 Holders: <b>{report.get('holder_count') if report.get('holder_count') is not None else '—'}</b>",
    ]
    if verdict["reasons"]:
        lines.append("⚠️ " + escape("; ".join(verdict["reasons"][:5])))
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
        lines.append(token_links(chain, report["address"]))
    return "\n".join(lines)[:4000]


def format_signal_alert(s: dict[str, Any]) -> str:
    """Telegram text for a stored consensus signal (the /api/v1/signals payload)."""
    name = escape(str(s.get("token_symbol") or short(s.get("token_address"))))
    entry = s.get("entry_price")
    lines = [
        f"📡 <b>CONSENSUS SIGNAL</b> · {name} <i>{escape(str(s.get('chain')))}</i>",
        f"{escape(str(s.get('level', '')).replace('_', ' '))} · score <b>{float(s.get('score', 0)):.0f}</b> · "
        f"{s.get('independent_buyers')} independent smart wallets",
        f"Reference price: {('$' + format(entry, '.6g')) if entry else 'unknown'}",
    ]
    reasons = [str(r) for r in (s.get("reasons") or [])][:3]
    if reasons:
        lines.append("<i>" + escape(" · ".join(reasons)) + "</i>")
    lines.append("<b>What this means:</b> several smart wallets that do NOT share a funder bought this token and the combined score reached your threshold. "
                 "It is a consensus, not a prediction.")
    lines.append(f"<b>Check first:</b> /check <code>{escape(str(s.get('token_address')))}</code> · /trades")
    lines.append(token_links(s.get("chain"), s.get("token_address")))
    lines.append("<i>Information only, not financial advice.</i>")
    return "\n".join(lines)[:4000]


def format_early_entry_alert(e: dict[str, Any]) -> str:
    name = escape(str(e.get("token_symbol") or short(e.get("token_address"))))
    delay = e.get("delay_seconds")
    when = "—" if delay is None else (f"{delay / 60:.0f} min" if delay < 7200 else f"{delay / 3600:.1f} h")
    return "\n".join([
        f"🚀 <b>EARLY ENTRY</b> · {name} <i>{escape(str(e.get('chain')))}</i>",
        f"Wallet <code>{escape(short(e.get('wallet')))}</code> bought {when} after creation · score <b>{float(e.get('score') or 0):.0f}</b>",
        "<b>What this means:</b> a wallet with a record of early buys bought this young token shortly after it was created. Early wallets are often wrong too.",
        token_links(e.get("chain"), e.get("token_address")),
    ])[:4000]
