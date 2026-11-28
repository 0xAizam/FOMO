"""Token discovery filters over the stored hot-token snapshot (no provider requests are made).

Every filter reads fields that are already in the snapshot rows. A row WITHOUT the field a filter needs is excluded by
that filter (a missing value never passes a threshold) and ``dropped_missing`` reports how many rows that affected.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

SMART_LEVELS = ("weak", "medium", "strong", "very_strong")

# name -> (type, description)
FILTERS: dict[str, tuple[str, str]] = {
    "chain": ("str", "network"), "q": ("str", "symbol or contract contains"),
    "min_heat": ("float", "FOMO heat score"), "min_liquidity_usd": ("float", ""), "min_market_cap_usd": ("float", ""),
    "max_market_cap_usd": ("float", ""), "min_volume_usd": ("float", ""), "min_holders": ("int", ""),
    "max_age_hours": ("float", "token age (needs the creation time; rows without it are excluded)"),
    "min_buy_sell_ratio": ("float", "needs activity data; usually only on enriched rows"),
    "min_smart_buyers": ("int", "distinct smart-money wallets that bought (stored trades)"),
    "min_smart_level": ("str", "weak|medium|strong|very_strong"), "min_net_inflow_usd": ("float", "smart-money net USD inflow"),
    "max_rug_ratio": ("float", "GMGN rug_ratio 0-1"), "verified_only": ("bool", "security actually checked"),
    "exclude_flagged": ("bool", "drop rows with risk flags (honeypot, rug risk, wash trading, ...)"),
    "lifecycle": ("str", "comma list of lifecycle stages (from the stored lifecycle history)"),
}

PRESETS: dict[str, dict[str, Any]] = {
    "fresh_smart_money": {"description": "Young tokens that several smart wallets already bought", "params": {
        "max_age_hours": 24, "min_smart_buyers": 2, "min_liquidity_usd": 20_000, "exclude_flagged": True}},
    "safe_momentum": {"description": "Hot tokens with real liquidity and no risk flags", "params": {
        "min_heat": 50, "min_liquidity_usd": 50_000, "exclude_flagged": True, "verified_only": True}},
    "whale_inflow": {"description": "Smart money is net buying", "params": {
        "min_net_inflow_usd": 5_000, "min_smart_level": "medium", "exclude_flagged": True}},
    "early_gems": {"description": "Very young tokens with at least one smart buyer", "params": {
        "max_age_hours": 6, "min_smart_buyers": 1, "min_liquidity_usd": 10_000}},
    "accumulating": {"description": "Tokens whose stored lifecycle says accumulation", "params": {
        "lifecycle": "accumulation,early_discovery", "min_liquidity_usd": 20_000, "exclude_flagged": True}},
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def age_hours(row: dict[str, Any], now: datetime) -> float | None:
    for key in ("open_timestamp", "created_at", "creation_timestamp"):
        value = row.get(key)
        if value is None:
            continue
        number = _num(value)
        try:
            if number is not None and number > 1e9:
                ts = number / 1000 if number > 1e12 else number
                return max(0.0, (now.timestamp() - ts) / 3600)
            if isinstance(value, str):
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return max(0.0, (now - (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))).total_seconds() / 3600)
        except (ValueError, OSError):
            continue
    return None


def _need(checks: list[tuple[bool, bool]], value: Any, test) -> None:
    checks.append((value is not None, value is not None and test(value)))


def normalize(params: dict[str, Any]) -> dict[str, Any]:
    """Validate a parameter dict (saved filters, presets, query strings). Raises ValueError with a clear message."""
    clean: dict[str, Any] = {}
    for key, value in params.items():
        if key not in FILTERS:
            raise ValueError(f"unknown filter '{key}'")
        if value in (None, "", False):
            continue
        kind = FILTERS[key][0]
        try:
            clean[key] = {"float": float, "int": int, "bool": bool, "str": str}[kind](value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"filter '{key}' must be a {kind}") from exc
    level = clean.get("min_smart_level")
    if level is not None and level not in SMART_LEVELS:
        raise ValueError("min_smart_level must be one of " + ", ".join(SMART_LEVELS))
    for key in ("max_rug_ratio",):
        if key in clean and not 0 <= clean[key] <= 1:
            raise ValueError(f"{key} must be between 0 and 1")
    return clean


def apply_filters(rows: list[dict[str, Any]], f: dict[str, Any], lifecycle: dict[tuple[str, str], str] | None = None,
                  now: datetime | None = None) -> tuple[list[dict[str, Any]], int]:
    """Returns (matching rows, number of rows excluded only because a needed field was missing)."""
    now = now or datetime.now(UTC)
    needle = str(f.get("q", "")).lower()
    stages = {s.strip() for s in str(f.get("lifecycle", "")).split(",") if s.strip()}
    out, missing = [], 0
    for r in rows:
        if f.get("chain") and r.get("chain") != f["chain"]:
            continue
        if needle and needle not in str(r.get("symbol") or "").lower() and needle not in str(r.get("address") or "").lower():
            continue
        sm = r.get("smart_money") or {}
        checks: list[tuple[bool, bool]] = []  # (has_value, passes)

        if "min_heat" in f:
            _need(checks, _num(r.get("heat")), lambda v: v >= f["min_heat"])
        if "min_liquidity_usd" in f:
            _need(checks, _num(r.get("liquidity_usd")), lambda v: v >= f["min_liquidity_usd"])
        if "min_market_cap_usd" in f:
            _need(checks, _num(r.get("market_cap_usd")), lambda v: v >= f["min_market_cap_usd"])
        if "max_market_cap_usd" in f:
            _need(checks, _num(r.get("market_cap_usd")), lambda v: v <= f["max_market_cap_usd"])
        if "min_volume_usd" in f:
            _need(checks, _num(r.get("volume_usd")), lambda v: v >= f["min_volume_usd"])
        if "min_holders" in f:
            _need(checks, _num(r.get("holders")), lambda v: v >= f["min_holders"])
        if "max_age_hours" in f:
            _need(checks, age_hours(r, now), lambda v: v <= f["max_age_hours"])
        if "min_buy_sell_ratio" in f:
            act = r.get("activity_24h") or {}
            _need(checks, _num(act.get("buys")) / _num(act.get("sells")) if _num(act.get("buys")) is not None and _num(act.get("sells")) else None,
                 lambda v: v >= f["min_buy_sell_ratio"])
        if "min_smart_buyers" in f:
            _need(checks, _num(sm.get("smart_buyers")) if sm else 0.0, lambda v: v >= f["min_smart_buyers"])
        if "min_smart_level" in f:
            _need(checks, SMART_LEVELS.index(sm["level"]) if sm.get("level") in SMART_LEVELS else (-1 if not sm else None),
                 lambda v: v >= SMART_LEVELS.index(f["min_smart_level"]))
        if "min_net_inflow_usd" in f:
            _need(checks, _num(sm.get("net_usd")) if sm else None, lambda v: v >= f["min_net_inflow_usd"])
        if "max_rug_ratio" in f:
            _need(checks, _num(r.get("rug_ratio")), lambda v: v <= f["max_rug_ratio"])
        if f.get("verified_only"):
            _need(checks, r.get("security_status"), lambda v: v == "ok")
        if f.get("exclude_flagged"):
            _need(checks, r.get("flags") if r.get("flags") is not None else None, lambda v: not v)
        if stages:
            _need(checks, (lifecycle or {}).get((r.get("chain"), str(r.get("address", "")).lower())), lambda v: v in stages)
        if any(not has for has, _ in checks) and all(ok for has, ok in checks if has):
            missing += 1
        if all(ok for _, ok in checks):
            out.append(r)
    return out, missing
