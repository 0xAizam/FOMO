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
    lines = [f"WHALE ALERT: {alert_type}", f"Trader: @{username}"]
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
    return f"<b>{title}</b>\n\n{body}"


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
    return f"<b>{title}</b>\n\n{body}"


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


def format_token_alert(alert_type: str, payload: dict[str, Any]) -> str:
    icon = {"GMGN_SMART_MONEY": "🧠", "GMGN_HOT_TOKEN": "🔥", "GMGN_WATCHLIST_MOVE": "⭐", "GMGN_WATCH_SIGNAL": "📡"}.get(alert_type, "🔔")
    title = alert_type.replace("GMGN_", "").replace("_", " ")
    lines = [f"{icon} <b>{escape(title)}</b>", escape(str(payload.get("text") or ""))]
    if payload.get("address"):
        lines.append(f"<code>{escape(payload['address'])}</code>")
        lines.append(token_links(payload.get("chain"), payload["address"]))
    return "\n".join(lines)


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
    lines.append(token_links(s.get("chain"), s.get("token_address")))
    lines.append("<i>Not financial advice. Run /check on the contract before acting.</i>")
    return "\n".join(lines)[:4000]


def format_early_entry_alert(e: dict[str, Any]) -> str:
    name = escape(str(e.get("token_symbol") or short(e.get("token_address"))))
    delay = e.get("delay_seconds")
    when = "—" if delay is None else (f"{delay / 60:.0f} min" if delay < 7200 else f"{delay / 3600:.1f} h")
    return "\n".join([
        f"🚀 <b>EARLY ENTRY</b> · {name} <i>{escape(str(e.get('chain')))}</i>",
        f"Wallet <code>{escape(short(e.get('wallet')))}</code> bought {when} after creation · score <b>{float(e.get('score') or 0):.0f}</b>",
        token_links(e.get("chain"), e.get("token_address")),
    ])[:4000]
