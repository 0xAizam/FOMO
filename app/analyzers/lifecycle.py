"""Token lifecycle stage (pure). Rules are evaluated in order; the first match wins and states its evidence.

Stages: ``newly_launched`` (< 1 h old), ``early_discovery``, ``accumulation``, ``momentum``, ``distribution``,
``declining``, ``inactive``, ``high_risk`` and - when none applies - ``consolidation`` (a neutral extra) or ``unknown``.  Inputs that are missing are listed in ``missing_inputs`` and lower
the confidence - a stage is never guessed from nothing.
"""

from __future__ import annotations

from typing import Any


def classify_lifecycle(
    age_hours: float | None,
    price_now: float | None = None,
    peak_price: float | None = None,
    change_24h_pct: float | None = None,
    liquidity_usd: float | None = None,
    volume_24h_usd: float | None = None,
    smart_net_flow_usd: float | None = None,
    smart_buyers: int | None = None,
    smart_sellers: int | None = None,
    smart_exits: int | None = None,
    risk_level: str | None = None,
) -> dict[str, Any]:
    inputs = {"age_hours": age_hours, "price_now": price_now, "peak_price": peak_price,
              "change_24h_pct": change_24h_pct, "liquidity_usd": liquidity_usd, "volume_24h_usd": volume_24h_usd,
              "smart_net_flow_usd": smart_net_flow_usd}
    missing = [k for k, v in inputs.items() if v is None]
    drawdown = None
    if price_now is not None and peak_price and peak_price > 0:
        drawdown = max(0.0, 1 - price_now / peak_price)
    buyers, sellers, exits = smart_buyers or 0, smart_sellers or 0, smart_exits or 0
    flow = smart_net_flow_usd

    stage, why = "unknown", ["not enough data to place the token in a stage"]
    if risk_level in ("critical", "high"):
        stage, why = "high_risk", [f"risk engine level is {risk_level}"]
    elif liquidity_usd is not None and liquidity_usd < 1000 or (drawdown is not None and drawdown >= 0.9):
        stage = "inactive"
        why = [f"liquidity ${liquidity_usd:,.0f}" if liquidity_usd is not None and liquidity_usd < 1000 else
               f"price is {drawdown:.0%} below its peak"]
    elif age_hours is not None and age_hours < 1:
        stage, why = "newly_launched", [f"token is only {age_hours * 60:.0f} minutes old"]
    elif drawdown is not None and drawdown >= 0.5:
        stage, why = "declining", [f"price is {drawdown:.0%} below its peak"]
    elif drawdown is not None and drawdown <= 0.25 and (
        (flow is not None and flow < 0 and sellers >= max(1, buyers)) or exits >= 2
    ):
        stage = "distribution"
        why = [f"price within {drawdown:.0%} of its peak", f"smart money is net selling ({sellers} sellers vs {buyers} buyers, {exits} exits)"]
    elif age_hours is not None and age_hours < 24 and buyers >= 1 and (flow is None or flow >= 0) and (drawdown is None or drawdown < 0.3):
        stage = "early_discovery"
        why = [f"token is {age_hours:.1f}h old", f"{buyers} smart wallet(s) buying, no net selling"]
    elif (age_hours is not None and age_hours >= 24 and buyers >= 2 and flow is not None and flow > 0
          and drawdown is not None and drawdown < 0.3 and not (change_24h_pct is not None and change_24h_pct >= 20)):
        stage = "accumulation"
        why = [f"{buyers} smart wallets net buying (${flow:,.0f}) while the price is within {drawdown:.0%} of its peak"]
    elif drawdown is not None and drawdown <= 0.2 and change_24h_pct is not None and change_24h_pct >= 20 and (flow is None or flow >= 0):
        stage = "momentum"
        why = [f"+{change_24h_pct:.0f}% in 24h", f"price within {drawdown:.0%} of its peak"]
    elif drawdown is not None or change_24h_pct is not None:
        stage = "consolidation"
        why = ["no strong trend, accumulation, distribution or decline signal"]
    known = len(inputs) - len(missing)
    confidence = "high" if known >= 6 else "medium" if known >= 4 else "low"
    if stage == "unknown":
        confidence = "low"
    return {
        "stage": stage, "confidence": confidence, "evidence": why, "missing_inputs": missing,
        "drawdown_from_peak": None if drawdown is None else round(drawdown, 4),
        "note": "A stage describes what the stored data shows; it is not a prediction.",
    }
