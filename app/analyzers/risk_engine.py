"""Risk engine: four independent risk groups combined into one transparent verdict (pure).

Groups (0 = no red flag found, 100 = maximum risk): ``contract``, ``liquidity_market``, ``holders`` and
``smart_money``.  A group whose data is missing is ``unknown`` - it is NEVER counted as safe, it lowers
``coverage``, and with too little coverage the overall level says so instead of reassuring.  The overall
score is ``0.65 * worst known group + 0.35 * mean of known groups``; a hard-stop gate (honeypot, ...) forces
``critical``.  The best possible answer is "no red flags found", never "safe".
"""

from __future__ import annotations

from typing import Any

GROUPS = ("contract", "liquidity_market", "holders", "smart_money")


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class _Group:
    def __init__(self, name: str) -> None:
        self.name, self.score, self.reasons, self.known = name, 0, [], False

    def add(self, points: int, text: str) -> None:
        self.score += points
        self.reasons.append(f"+{points} {text}")

    def out(self) -> dict[str, Any]:
        level = "unknown" if not self.known else "high" if self.score >= 55 else "medium" if self.score >= 25 else "low"
        return {"score": min(100, self.score) if self.known else None, "level": level, "reasons": self.reasons}


def _contract(g: _Group, gate: dict[str, Any] | None, security: dict[str, Any]) -> None:
    if gate is None and not security:
        return
    g.known = gate is not None and gate.get("status") != "unverified" or bool(security)
    if gate and gate.get("status") == "blocked":
        g.known = True
        g.add(90, "hard-stop: " + ", ".join(gate.get("reasons") or ["blocked"]))
    for side in ("buy", "sell"):
        tax = _num(security.get(f"{side}_tax"))
        if tax is not None:
            tax = tax / 100 if tax > 1 else tax
            if tax >= 0.10:
                g.add(20, f"{side} tax {tax:.0%}")
            elif tax >= 0.05:
                g.add(10, f"{side} tax {tax:.0%}")
    if security.get("renounced_mint") in (False, 0):
        g.add(15, "mint authority is not renounced")
    if security.get("renounced_freeze_account") in (False, 0):
        g.add(15, "freeze authority is not renounced")
    if security.get("is_blacklist") in (True, 1, "yes"):
        g.add(15, "blacklist function present")


def _liquidity(g: _Group, m: dict[str, Any]) -> None:
    liq, mcap, vol = _num(m.get("liquidity_usd")), _num(m.get("market_cap_usd")), _num(m.get("volume_24h_usd"))
    age, ch1h = _num(m.get("age_hours")), _num(m.get("change_1h_pct"))
    if liq is None:
        return
    g.known = True
    if liq < 5_000:
        g.add(45, f"liquidity only ${liq:,.0f}")
    elif liq < 25_000:
        g.add(25, f"thin liquidity ${liq:,.0f}")
    elif liq < 75_000:
        g.add(10, f"modest liquidity ${liq:,.0f}")
    if mcap and liq:
        ratio = liq / mcap
        if ratio < 0.02:
            g.add(25, f"liquidity is {ratio:.1%} of market cap (easy to crash)")
        elif ratio < 0.05:
            g.add(12, f"liquidity is {ratio:.1%} of market cap")
    if vol is not None and liq and vol / liq > 40:
        g.add(10, f"24h volume is {vol / liq:.0f}x liquidity (possible wash trading)")
    if age is not None and age < 1:
        g.add(10, f"token is only {age * 60:.0f} minutes old")
    if ch1h is not None and ch1h <= -40:
        g.add(20, f"price fell {abs(ch1h):.0f}% in the last hour")


def _holders(g: _Group, holders: dict[str, Any] | None) -> None:
    if not holders:
        return
    g.known = True
    g.score = int(holders["risk"]["score"])
    g.reasons = list(holders["risk"]["reasons"]) or []


def _smart(g: _Group, s: dict[str, Any] | None) -> None:
    if not s or not (s.get("buyers") or s.get("sellers")):
        return
    g.known = True
    buyers, sellers, exits = s.get("buyers", 0), s.get("sellers", 0), s.get("exits", 0)
    pressure = _num(s.get("net_pressure"))
    if exits >= 2:
        g.add(30, f"{exits} smart wallets fully exited")
    elif exits == 1:
        g.add(12, "a smart wallet fully exited")
    if pressure is not None and pressure <= -0.3:
        g.add(25, f"smart money is net selling ({pressure:.0%} pressure)")
    elif pressure is not None and pressure < 0:
        g.add(10, "smart money is slightly net selling")
    if sellers > buyers:
        g.add(10, f"more smart sellers ({sellers}) than buyers ({buyers})")
    if s.get("buyers_in_one_cluster"):
        g.add(20, "all smart buyers belong to one wallet cluster (looks like one actor)")
    if s.get("rated_poor_share") is not None and s["rated_poor_share"] >= 0.5:
        g.add(10, "most buyers have an unprofitable track record")


def assess(
    gate: dict[str, Any] | None = None,
    security: dict[str, Any] | None = None,
    market: dict[str, Any] | None = None,
    holders: dict[str, Any] | None = None,
    smart: dict[str, Any] | None = None,
) -> dict[str, Any]:
    groups = {name: _Group(name) for name in GROUPS}
    _contract(groups["contract"], gate, security or {})
    _liquidity(groups["liquidity_market"], market or {})
    _holders(groups["holders"], holders)
    _smart(groups["smart_money"], smart)
    out = {name: g.out() for name, g in groups.items()}
    known = [g.score for g in groups.values() if g.known]
    min_known = [min(100, s) for s in known]
    coverage = len(known) / len(GROUPS)
    missing = [n for n, g in groups.items() if not g.known]
    hard_stop = bool(gate and gate.get("status") == "blocked")
    if not known:
        overall, level = None, "unknown"
    else:
        overall = round(0.65 * max(min_known) + 0.35 * sum(min_known) / len(min_known))
        level = "critical" if hard_stop or overall >= 75 else "high" if overall >= 55 else "medium" if overall >= 30 else "low"
        if hard_stop:
            overall = max(overall, 90)
    notes = []
    if missing:
        notes.append("No data for: " + ", ".join(missing) + ". Missing data is not counted as safe.")
    if known and coverage < 0.5 and level == "low":
        level = "unknown"
        notes.append("Too little data to call this low risk.")
    label = {"critical": "CRITICAL - avoid", "high": "HIGH risk", "medium": "MEDIUM risk - check manually",
             "low": "No red flags found (not a guarantee)", "unknown": "Not enough data"}[level]
    return {"overall": overall, "level": level, "label": label, "coverage": round(coverage, 2), "groups": out, "notes": notes}
