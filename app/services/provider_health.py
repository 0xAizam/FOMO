"""Provider health monitor: success rate, latency, failures, failovers and a plain status per data provider.

Every provider call records its outcome here (``record``). Each process keeps its own counters; the worker and the API
publish theirs (``publish``) to the database so ``/api/v1/providers/health`` shows the combined picture. Error TEXT is
never stored - only the exception type - so a URL with a token can never end up here.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

RECENT = 50
IDLE_AFTER = 15 * 60
KEY_PREFIX = "provider_health:"
_lock = threading.Lock()
_stats: dict[str, dict[str, Any]] = {}
ROLE = {"name": "api"}


def _new() -> dict[str, Any]:
    return {"requests": 0, "failures": 0, "rate_limited": 0, "consecutive_failures": 0, "last_success_at": None,
            "last_failure_at": None, "last_error": None, "failovers": {}, "recent": deque(maxlen=RECENT)}


def record(provider: str, ok: bool, latency_ms: float | None = None, error: str | None = None, rate_limited: bool = False) -> None:
    now = time.time()
    with _lock:
        s = _stats.setdefault(provider, _new())
        s["requests"] += 1
        s["recent"].append((now, bool(ok), float(latency_ms) if latency_ms is not None else None))
        if ok:
            s["consecutive_failures"], s["last_success_at"] = 0, now
        else:
            s["failures"] += 1
            s["rate_limited"] += 1 if rate_limited else 0
            s["consecutive_failures"] += 1
            s["last_failure_at"], s["last_error"] = now, (error or "error")[:80]


def record_failover(from_provider: str, to_provider: str) -> None:
    with _lock:
        s = _stats.setdefault(from_provider, _new())
        s["failovers"][to_provider] = s["failovers"].get(to_provider, 0) + 1


def reset() -> None:
    with _lock:
        _stats.clear()


def _plain(s: dict[str, Any]) -> dict[str, Any]:
    return {**s, "failovers": dict(s["failovers"]), "recent": [list(r) for r in s["recent"]]}


def snapshot() -> dict[str, dict[str, Any]]:
    with _lock:
        return {name: _plain(s) for name, s in _stats.items()}


def merge(parts: list[dict[str, dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for part in parts:
        for name, s in part.items():
            m = out.setdefault(name, {"requests": 0, "failures": 0, "rate_limited": 0, "consecutive_failures": 0, "last_success_at": None,
                                      "last_failure_at": None, "last_error": None, "failovers": {}, "recent": []})
            m["requests"] += s.get("requests", 0)
            m["failures"] += s.get("failures", 0)
            m["rate_limited"] += s.get("rate_limited", 0)
            m["recent"] += [list(r) for r in s.get("recent", [])]
            for key in ("last_success_at", "last_failure_at"):
                if s.get(key) and (m[key] is None or s[key] > m[key]):
                    m[key] = s[key]
                    if key == "last_failure_at":
                        m["last_error"] = s.get("last_error")
            for to, n in (s.get("failovers") or {}).items():
                m["failovers"][to] = m["failovers"].get(to, 0) + n
            # the streak of the process that failed last is the one that matters
            if s.get("last_failure_at") and (s.get("last_failure_at") or 0) >= (m["last_failure_at"] or 0):
                m["consecutive_failures"] = s.get("consecutive_failures", 0)
    return out


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts else None


def describe(name: str, s: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    recent = sorted(s.get("recent", []), key=lambda r: r[0])[-RECENT:]
    ok_rate = sum(1 for r in recent if r[1]) / len(recent) if recent else None
    latencies = [r[2] for r in recent if r[1] and r[2] is not None]
    avg = sum(latencies) / len(latencies) if latencies else None
    last_seen = max([t for t in (s.get("last_success_at"), s.get("last_failure_at")) if t], default=None)
    if not recent or (last_seen and now - last_seen > IDLE_AFTER and s.get("consecutive_failures", 0) == 0):
        status = "idle" if not recent or ok_rate is None or ok_rate >= 0.8 else "degraded"
    elif s.get("consecutive_failures", 0) >= 5 or (len(recent) >= 5 and ok_rate is not None and ok_rate < 0.3):
        status = "down"
    elif s.get("consecutive_failures", 0) >= 2 or (ok_rate is not None and ok_rate < 0.8) or (avg is not None and avg > 5000):
        status = "degraded"
    else:
        status = "healthy"
    return {"provider": name, "status": status, "requests": s.get("requests", 0), "failures": s.get("failures", 0),
            "rate_limited": s.get("rate_limited", 0), "success_rate_recent": None if ok_rate is None else round(ok_rate, 3),
            "avg_latency_ms": None if avg is None else round(avg), "consecutive_failures": s.get("consecutive_failures", 0),
            "last_success_at": _iso(s.get("last_success_at")), "last_failure_at": _iso(s.get("last_failure_at")),
            "last_error_type": s.get("last_error"), "failovers": s.get("failovers", {})}


async def publish(session: AsyncSession) -> None:
    from app.services.smart_money import save_snapshot

    await save_snapshot(session, KEY_PREFIX + ROLE["name"], snapshot())
    await session.commit()


async def combined(session: AsyncSession) -> list[dict[str, Any]]:
    """Own counters + whatever the other process published."""
    from app.services.smart_money import load_snapshot

    other = "worker" if ROLE["name"] != "worker" else "api"
    stored, _ = await load_snapshot(session, KEY_PREFIX + other)
    parts = [snapshot()] + ([stored] if isinstance(stored, dict) else [])
    return [describe(name, s) for name, s in sorted(merge(parts).items())]
