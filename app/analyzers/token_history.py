"""What the stored token snapshots say about liquidity and holders over time (pure functions).

The providers return no history, so the worker records snapshots itself (``token_snapshots``). Every verdict here needs enough of them
(at least ``MIN_POINTS`` spanning ``MIN_SPAN_SECONDS``); otherwise the answer is ``unknown`` - never "fine".
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

MIN_POINTS = 3
MIN_SPAN_SECONDS = 30 * 60
WINDOW_SECONDS = 24 * 3600


def _ts(value: datetime) -> float:
    return value.timestamp()


def _series(snaps: list[dict[str, Any]], key: str, now: float, window: float) -> list[tuple[float, float]]:
    return sorted((_ts(s["at"]), float(s[key])) for s in snaps if s.get(key) is not None and now - window <= _ts(s["at"]) <= now)


def _enough(points: list[tuple[float, float]]) -> bool:
    return len(points) >= MIN_POINTS and points[-1][0] - points[0][0] >= MIN_SPAN_SECONDS


def liquidity_removal(snaps: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Drop of the latest liquidity from its peak within 24 h. >= 50 % = confirmed (a measured fact), >= 30 % = potential."""
    pts = _series(snaps, "liquidity_usd", _ts(now), WINDOW_SECONDS)
    if not _enough(pts):
        return {"status": "unknown", "evidence": f"only {len(pts)} liquidity snapshot(s) in the last 24h (needs {MIN_POINTS} over 30+ minutes)"}
    peak_ts, peak = max(pts, key=lambda p: p[1])
    latest = pts[-1][1]
    if peak <= 0:
        return {"status": "unknown", "evidence": "liquidity peak is zero"}
    drop = 1 - latest / peak
    ev = f"liquidity fell {drop:.0%} from ${peak:,.0f} to ${latest:,.0f} ({(pts[-1][0] - peak_ts) / 60:.0f} min after the peak)"
    if drop >= 0.50:
        return {"status": "confirmed", "severity": "high", "drop": round(drop, 4), "evidence": ev}
    if drop >= 0.30:
        return {"status": "potential", "severity": "medium", "drop": round(drop, 4), "evidence": ev}
    return {"status": "passed", "drop": round(max(drop, 0.0), 4), "evidence": f"liquidity within {max(drop, 0.0):.0%} of its 24h peak (${latest:,.0f})"}


def holder_growth(snaps: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Abnormal holder growth: the count more than doubled within 6 h (from at least 100 holders) or grew >= 50 % within 1 h."""
    pts = _series(snaps, "holders", _ts(now), 6 * 3600)
    if not _enough(pts):
        return {"status": "unknown", "evidence": f"only {len(pts)} holder-count snapshot(s) in the last 6h (needs {MIN_POINTS} over 30+ minutes)"}
    latest_ts, latest = pts[-1]
    first = pts[0][1]
    hour_ago = [p for p in pts if latest_ts - p[0] >= 3600]
    base_hour = hour_ago[-1][1] if hour_ago else None
    if first >= 100 and latest >= 2 * first:
        return {"status": "potential", "severity": "medium", "growth": round(latest / first - 1, 4),
                "evidence": f"holders grew from {first:,.0f} to {latest:,.0f} (+{latest / first - 1:.0%}) within {(latest_ts - pts[0][0]) / 3600:.1f}h"}
    if base_hour and base_hour >= 100 and latest >= 1.5 * base_hour:
        return {"status": "potential", "severity": "medium", "growth": round(latest / base_hour - 1, 4),
                "evidence": f"holders grew {latest / base_hour - 1:.0%} in the last hour ({base_hour:,.0f} to {latest:,.0f})"}
    return {"status": "passed", "growth": round(latest / first - 1, 4) if first else None,
            "evidence": f"holders {first:,.0f} to {latest:,.0f} over {(latest_ts - pts[0][0]) / 3600:.1f}h: no abnormal jump"}


def summary(snaps: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    ordered = sorted(snaps, key=lambda s: _ts(s["at"]))
    return {"snapshots": len(ordered), "first_at": ordered[0]["at"] if ordered else None, "last_at": ordered[-1]["at"] if ordered else None,
            "liquidity_removal": liquidity_removal(ordered, now), "holder_growth": holder_growth(ordered, now)}
