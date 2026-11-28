"""Data quality metadata: where a value came from, when, how complete it is and how far to trust it."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def describe(source: str, as_of: datetime | None, values: dict[str, Any], expected: list[str] | None = None,
             live: bool = True, now: datetime | None = None) -> dict[str, Any]:
    """``values`` = the fields that matter; completeness = share of ``expected`` (default: all keys) that are not None."""
    now = now or datetime.now(UTC)
    keys = expected or list(values)
    present = [k for k in keys if values.get(k) is not None]
    completeness = round(len(present) / len(keys), 3) if keys else 0.0
    age = None
    if as_of is not None:
        age = max(0, int((now - (as_of if as_of.tzinfo else as_of.replace(tzinfo=UTC))).total_seconds()))
    if completeness >= 0.8 and live and (age is None or age <= 600):
        confidence = "high"
    elif completeness >= 0.5 and (age is None or age <= 6 * 3600):
        confidence = "medium"
    else:
        confidence = "low"
    return {"source": source, "as_of": as_of, "age_seconds": age, "completeness": completeness,
            "missing": [k for k in keys if values.get(k) is None], "confidence": confidence, "live": live}
