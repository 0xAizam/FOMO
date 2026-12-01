"""Per-risk checks with an explicit status (pure).

Every check returns ``risk_type``, ``status`` (``confirmed`` / ``potential`` / ``passed`` / ``unknown``), ``severity``
(``critical`` / ``high`` / ``medium`` / ``low`` or None when passed or unknown), ``confidence``, ``evidence``,
``detected_at`` and ``source``. A missing input is ALWAYS ``unknown`` - never ``passed``.

Inputs come from an inspector report (GMGN token info / security / holders) and, optionally, stored smart-money
behaviour. Checks that need history the app does not have yet (liquidity removal, holder growth) say so.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

SEV_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1, None: 0}
SRC_SEC, SRC_HOLD, SRC_INFO, SRC_SMART = "gmgn token security", "gmgn token holders (top 100)", "gmgn token info", "stored smart-money trades"
SRC_HISTORY = "token snapshots recorded by the worker"


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _yes(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        return True if v in {"yes", "true", "1"} else False if v in {"no", "false", "0"} else None
    if isinstance(value, (int, float)):
        return bool(value)
    return None


def _fraction(value: Any) -> float | None:
    n = _num(value)
    return None if n is None else (n / 100 if n > 1 else n)


def check(risk_type: str, status: str, severity: str | None, confidence: str, evidence: str, source: str, at: datetime) -> dict[str, Any]:
    return {"risk_type": risk_type, "status": status, "severity": severity if status in ("confirmed", "potential") else None,
            "confidence": confidence, "evidence": evidence, "source": source, "detected_at": at}


def build_checks(report: dict[str, Any], smart: dict[str, Any] | None, now: datetime, history: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sec = report.get("security") or {}
    chain = report.get("chain")
    stats = report.get("stats") or {}
    holders = (report.get("holders") or {}).get("metrics") if report.get("holders") else None
    liq, vol = _num(report.get("liquidity_usd")), _num(report.get("volume_24h_usd"))
    out: list[dict[str, Any]] = []

    def add(*a):
        out.append(check(*a, now))

    # --- honeypot
    flags = [_yes(sec.get(k)) for k in ("is_honeypot", "honeypot", "can_not_sell")]
    if any(f is True for f in flags):
        add("honeypot", "confirmed", "critical", "high", "GMGN flags the token as a honeypot (sells fail)", SRC_SEC)
    elif chain == "sol":
        add("honeypot", "unknown", None, "low", "GMGN does not detect honeypots on Solana; check sell simulation elsewhere", SRC_SEC)
    elif any(f is False for f in flags):
        add("honeypot", "passed", None, "medium", "GMGN reports no honeypot", SRC_SEC)
    else:
        add("honeypot", "unknown", None, "low", "no honeypot field returned", SRC_SEC)

    # --- rug pull risk (provider estimate)
    rug = _num(sec.get("rug_ratio"))
    if rug is None:
        add("rug_pull_risk", "unknown", None, "low", "no rug_ratio returned", SRC_SEC)
    elif rug > 0.30:
        add("rug_pull_risk", "potential", "high", "medium", f"GMGN rug_ratio {rug:.2f} (> 0.30); an estimate, not proof", SRC_SEC)
    elif rug >= 0.10:
        add("rug_pull_risk", "potential", "medium", "medium", f"GMGN rug_ratio {rug:.2f}", SRC_SEC)
    else:
        add("rug_pull_risk", "passed", None, "medium", f"GMGN rug_ratio {rug:.2f} (< 0.10)", SRC_SEC)

    # --- liquidity
    if liq is None:
        add("low_liquidity", "unknown", None, "low", "no liquidity value returned", SRC_INFO)
    elif liq < 5_000:
        add("low_liquidity", "confirmed", "high", "high", f"liquidity ${liq:,.0f}", SRC_INFO)
    elif liq < 25_000:
        add("low_liquidity", "potential", "medium", "high", f"liquidity ${liq:,.0f}", SRC_INFO)
    else:
        add("low_liquidity", "passed", None, "high", f"liquidity ${liq:,.0f}", SRC_INFO)
    lr = (history or {}).get("liquidity_removal")
    if lr and lr["status"] != "unknown":
        add("liquidity_removal", lr["status"], lr.get("severity"), "high" if lr["status"] == "confirmed" else "medium", lr["evidence"], SRC_HISTORY)
    else:
        add("liquidity_removal", "unknown", None, "low", (lr or {}).get("evidence") or "no liquidity history stored for this token yet", SRC_HISTORY)

    # --- wash trading / suspicious volume
    wash_flag = sec.get("is_wash_trading")
    wash_holders = (holders or {}).get("wash_trader_wallets") if holders else None
    if _yes(wash_flag) is True:
        add("wash_trading", "confirmed", "high", "medium", "GMGN flags wash trading", SRC_SEC)
    elif wash_holders:
        add("wash_trading", "potential", "medium", "low", f"{wash_holders} top holder(s) tagged as wash traders", SRC_HOLD)
    elif _yes(wash_flag) is False:
        add("wash_trading", "passed", None, "medium", "GMGN reports no wash trading", SRC_SEC)
    else:
        add("wash_trading", "unknown", None, "low", "no wash-trading field returned", SRC_SEC)
    if vol is None or not liq:
        add("suspicious_volume", "unknown", None, "low", "needs 24h volume and liquidity", SRC_INFO)
    else:
        ratio = vol / liq
        sev = "high" if ratio > 100 else "medium"
        if ratio > 40:
            add("suspicious_volume", "potential", sev, "low", f"24h volume is {ratio:.0f}x liquidity", SRC_INFO)
        else:
            add("suspicious_volume", "passed", None, "low", f"24h volume is {ratio:.1f}x liquidity", SRC_INFO)

    # --- holders
    top10 = (holders or {}).get("top10_pct") if holders else None
    top10 = top10 if top10 is not None else _fraction(stats.get("top_10_holder_rate"))
    if top10 is None:
        add("holder_concentration", "unknown", None, "low", "no holder data", SRC_HOLD)
    elif top10 >= 0.50:
        add("holder_concentration", "confirmed", "high", "high", f"top 10 holders own {top10:.0%}", SRC_HOLD)
    elif top10 >= 0.35:
        add("holder_concentration", "potential", "medium", "high", f"top 10 holders own {top10:.0%}", SRC_HOLD)
    else:
        add("holder_concentration", "passed", None, "high", f"top 10 holders own {top10:.0%}", SRC_HOLD)

    dev_pct = (holders or {}).get("dev_pct") if holders else None
    dev_stat = _fraction(stats.get("creator_hold_rate"))
    dev = dev_pct if dev_pct is not None else dev_stat
    status_flag = sec.get("creator_token_status")
    if dev is not None and dev >= 0.10:
        add("dev_wallet_holdings", "confirmed", "high", "high", f"creator wallets hold {dev:.0%}", SRC_HOLD)
    elif (dev is not None and dev >= 0.05) or status_flag == "creator_hold":
        add("dev_wallet_holdings", "potential", "medium", "medium", f"creator still holds (status {status_flag or 'n/a'}, {('%.0f%%' % (dev * 100)) if dev is not None else 'share unknown'})", SRC_SEC)
    elif dev is not None or status_flag == "creator_close":
        add("dev_wallet_holdings", "passed", None, "medium", f"creator holds {('%.1f%%' % (dev * 100)) if dev is not None else 'nothing'} ({status_flag or 'n/a'})", SRC_HOLD)
    else:
        add("dev_wallet_holdings", "unknown", None, "low", "no creator holding data", SRC_HOLD)

    for key, label, risk in (("insider_pct", "insider (rat trader)", "insider_wallet_holdings"), ("bundler_pct", "bundler", "bundler_activity")):
        value = (holders or {}).get(key) if holders else None
        if value is None:
            alt = _fraction(stats.get("bundler_trader_rate")) if key == "bundler_pct" else None
            if alt is not None and alt >= 0.5:
                add(risk, "potential", "medium", "low", f"{alt:.0%} of trading volume comes from bundle bots", SRC_INFO)
            else:
                add(risk, "unknown", None, "low", "no holder data", SRC_HOLD)
        else:
            hi, mid = (0.20, 0.10) if key == "bundler_pct" else (0.10, 0.03)
            if value >= hi:
                add(risk, "confirmed", "high", "high", f"{label} wallets hold {value:.0%}", SRC_HOLD)
            elif value >= mid:
                add(risk, "potential", "medium", "medium", f"{label} wallets hold {value:.0%}", SRC_HOLD)
            else:
                add(risk, "passed", None, "medium", f"{label} wallets hold {value:.0%}", SRC_HOLD)

    # --- authorities and permissions
    for key, risk, label in (("renounced_mint", "mint_authority", "mint"), ("renounced_freeze_account", "freeze_authority", "freeze")):
        if chain != "sol":
            add(risk, "unknown", None, "low", f"{label} authority is a Solana concept; see contract_permissions", SRC_SEC)
            continue
        value = sec.get(key)
        if value in (False, 0, "false"):
            add(risk, "confirmed", "high", "high", f"{label} authority is NOT renounced", SRC_SEC)
        elif value in (True, 1, "true"):
            add(risk, "passed", None, "high", f"{label} authority renounced", SRC_SEC)
        else:
            add(risk, "unknown", None, "low", f"no {label}-authority field returned", SRC_SEC)
    if chain == "sol":
        add("contract_permissions", "unknown", None, "low", "covered by the mint / freeze checks on Solana", SRC_SEC)
    else:
        renounced, open_src = sec.get("owner_renounced"), sec.get("open_source")
        black = _yes(sec.get("is_blacklist"))
        if black:
            add("contract_permissions", "confirmed", "high", "high", "contract has a blacklist function", SRC_SEC)
        elif _yes(renounced) is False or _yes(open_src) is False:
            why = []
            if _yes(renounced) is False:
                why.append("ownership not renounced")
            if _yes(open_src) is False:
                why.append("source code not verified")
            add("contract_permissions", "potential", "medium", "medium", ", ".join(why), SRC_SEC)
        elif _yes(renounced) is True and _yes(open_src) is True:
            add("contract_permissions", "passed", None, "medium", "ownership renounced and source verified", SRC_SEC)
        else:
            add("contract_permissions", "unknown", None, "low", "ownership / source-verification fields missing or 'unknown'", SRC_SEC)

    # --- liquidity pool burn / lock
    if "burn_status" not in sec:
        add("lp_lock", "unknown", None, "low", "no LP burn/lock field returned", SRC_SEC)
    elif str(sec.get("burn_status")).lower() == "burn":
        add("lp_lock", "passed", None, "medium", "liquidity pool tokens are burned", SRC_SEC)
    else:
        add("lp_lock", "potential", "medium", "low", "LP not burned; GMGN does not report time locks, so a lock cannot be ruled out", SRC_SEC)

    # --- transfers, growth, selling
    received = (holders or {}).get("received_pct") if holders else None
    if received is None:
        add("suspicious_transfers", "unknown", None, "low", "no holder data", SRC_HOLD)
    elif received >= 0.40:
        add("suspicious_transfers", "potential", "high", "medium", f"{received:.0%} of supply was received by transfer, not bought", SRC_HOLD)
    elif received >= 0.20:
        add("suspicious_transfers", "potential", "medium", "medium", f"{received:.0%} of supply was received by transfer", SRC_HOLD)
    else:
        add("suspicious_transfers", "passed", None, "medium", f"{received:.0%} of supply received by transfer", SRC_HOLD)
    hg = (history or {}).get("holder_growth")
    if hg and hg["status"] != "unknown":
        add("abnormal_holder_growth", hg["status"], hg.get("severity"), "medium", hg["evidence"], SRC_HISTORY)
    else:
        add("abnormal_holder_growth", "unknown", None, "low", (hg or {}).get("evidence") or "no holder-count history stored for this token yet", SRC_HISTORY)
    if not smart or not (smart.get("buyers") or smart.get("sellers")):
        add("coordinated_selling", "unknown", None, "low", "no stored smart-money trades for this token", SRC_SMART)
    elif smart.get("exits", 0) >= 2 or (smart.get("sellers", 0) >= 3 and not smart.get("buyers")):
        add("coordinated_selling", "potential", "medium", "medium", f"{smart.get('exits', 0)} smart wallets fully exited, {smart.get('sellers', 0)} sellers vs {smart.get('buyers', 0)} buyers", SRC_SMART)
    else:
        add("coordinated_selling", "passed", None, "low", "no clustered smart-money exits in the stored trades", SRC_SMART)
    return out


def summarize(checks: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("confirmed", "potential", "passed", "unknown")}
    worst = max((c["severity"] for c in checks if c["status"] in ("confirmed", "potential")), key=lambda s: SEV_RANK[s], default=None)
    confirmed_worst = max((c["severity"] for c in checks if c["status"] == "confirmed"), key=lambda s: SEV_RANK[s], default=None)
    level = "critical" if confirmed_worst == "critical" else "high" if confirmed_worst == "high" else \
        "medium" if worst in ("high", "medium") else "low" if worst == "low" else ("unknown" if counts["passed"] == 0 else "none_found")
    return {"counts": counts, "worst_severity": worst, "level": level, "checked": counts["passed"] + counts["confirmed"] + counts["potential"],
            "total": len(checks),
            "note": "Unknown means the data was not available - it is never counted as passed. 'none_found' is not a guarantee."}
