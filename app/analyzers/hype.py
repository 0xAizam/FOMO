"""Token hype from what can be read without an X API key (pure functions).

Sources, each one reported separately so a missing source is never mistaken for "no hype":
* paid promotion  - DexScreener boosts (someone paid to push the token: attention, not organic interest);
* GMGN hot searches - what people are actually looking up right now;
* tracked X posts - tweets someone asked the app to follow; engagement growth per hour from our own samples (the public embed endpoint);
* social presence  - the project links an X account / Telegram / website on DexScreener.
Nothing here reads X search: X offers no key-less way to do that, so the score says how much of the picture it could see (``seen``)."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any


def _ts(value: Any) -> float:
    return value.timestamp() if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def engagement(likes: int | None, replies: int | None) -> float:
    return float(likes or 0) + 2.0 * float(replies or 0)


def post_velocity(samples: list[dict[str, Any]], max_hours: float = 6.0) -> float | None:
    """Engagement gained per hour over the last ``max_hours`` of samples; ``None`` with fewer than two samples (unknown, not zero)."""
    pts = sorted((_ts(s["t"]), engagement(s.get("likes"), s.get("replies"))) for s in samples or [])
    if len(pts) < 2:
        return None
    last_t, last_e = pts[-1]
    base = next((p for p in pts if last_t - p[0] <= max_hours * 3600), pts[0])
    hours = (last_t - base[0]) / 3600
    if hours < 0.05:
        return None
    return max(0.0, (last_e - base[1]) / hours)


def score_hype(entry: dict[str, Any]) -> dict[str, Any]:
    """0-100 from the sources that were readable. ``entry``: boosts_active, fresh_boost_hours, gmgn_rank, links, tweets [{engagement, velocity}], seen {source: bool}."""
    parts: list[dict[str, Any]] = []
    evidence: list[str] = []
    boosts = entry.get("boosts_active")
    if boosts:
        pts = min(30.0, 10.0 * math.log2(1 + boosts / 10))
        parts.append({"source": "paid_promotion", "points": round(pts, 1), "max": 30})
        evidence.append(f"{boosts} active DexScreener boosts (paid promotion, not organic)")
    fresh = entry.get("fresh_boost_hours")
    if fresh is not None and fresh <= 3:
        parts.append({"source": "fresh_promotion", "points": 8.0, "max": 8})
        evidence.append("first seen in the boost feed in the last 3 hours")
    rank = entry.get("gmgn_rank")
    if rank:
        pts = 30.0 * max(0.0, 1 - (rank - 1) / 30)
        parts.append({"source": "searches", "points": round(pts, 1), "max": 30})
        evidence.append(f"#{rank} in GMGN's hot searches right now")
    tweets = entry.get("tweets") or []
    vel = [t["velocity"] for t in tweets if t.get("velocity") is not None]
    if tweets:
        total = sum(t.get("engagement") or 0 for t in tweets)
        if vel:
            pts = min(40.0, 12.0 * math.log10(1 + sum(vel)))
            parts.append({"source": "x_posts", "points": round(pts, 1), "max": 40})
            evidence.append(f"{len(tweets)} tracked X post(s): about {sum(vel):,.0f} engagement/hour, {total:,.0f} in total")
        else:
            evidence.append(f"{len(tweets)} tracked X post(s) with {total:,.0f} engagement so far (growth per hour needs a second sample)")
    links = entry.get("links") or {}
    pres = sum(p for k, p in (("twitter", 4), ("telegram", 3), ("website", 3)) if links.get(k))
    if pres:
        parts.append({"source": "social_presence", "points": float(pres), "max": 10})
        evidence.append("links: " + ", ".join(k for k in ("twitter", "telegram", "website") if links.get(k)))
    total_pts = min(100.0, sum(p["points"] for p in parts))
    seen = entry.get("seen") or {}
    return {"score": round(total_pts, 1), "level": "high" if total_pts >= 60 else "medium" if total_pts >= 35 else "low" if total_pts >= 15 else "none",
            "components": parts, "evidence": evidence, "organic_share_note": "Paid boosts and links are promotion; only searches and X engagement growth show people reacting.",
            "unknown_sources": [name for name, ok in seen.items() if not ok]}
