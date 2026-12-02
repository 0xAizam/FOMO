"""Hype: DexScreener promotion, GMGN searches and tracked X posts - everything readable without an X API key.

``refresh`` (worker, every 10 minutes) stores one state snapshot and samples the engagement of every tracked post.
X search itself cannot be read without a key (Nitter is gone, the timeline embed is unreachable), so the module says what it could and could not see."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analyzers import hype as hy
from app.database.models import HypePost
from app.services.smart_money import load_snapshot, save_snapshot
from app.services.wallet_intel import _aware

LOGGER = logging.getLogger(__name__)
STATE_KEY = "hype_state"
DEX = "https://api.dexscreener.com"
TWEET_API = "https://cdn.syndication.twimg.com/tweet-result"
CHAINS = {"solana": "sol", "bsc": "bsc", "base": "base", "ethereum": "eth", "robinhood": "robinhood"}
TWEET_RX = re.compile(r"(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/(?:#!/)?([A-Za-z0-9_]{1,15})/status(?:es)?/(\d{1,25})")
MAX_POSTS_PER_TOKEN = 10
KEEP_SAMPLES = 120


def parse_tweet_url(text: str) -> tuple[str, str] | None:
    m = TWEET_RX.search(text or "")
    return (m.group(1), m.group(2)) if m else None


async def fetch_tweet(client: httpx.AsyncClient, tweet_id: str) -> dict[str, Any] | None:
    """Public embed data of one post (text, author, likes, replies, time); ``None`` when X does not serve it (deleted, protected, blocked)."""
    try:
        r = await client.get(TWEET_API, params={"id": tweet_id, "token": "a"}, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200 or not r.content:
            return None
        d = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not d.get("id_str"):
        return None
    return {"text": d.get("text"), "author": (d.get("user") or {}).get("screen_name"), "likes": d.get("favorite_count"), "replies": d.get("conversation_count"),
            "posted_at": d.get("created_at")}


async def _get_json(client: httpx.AsyncClient, path: str) -> Any:
    try:
        r = await client.get(DEX + path)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def _key(chain_id: str, address: str) -> str | None:
    chain = CHAINS.get(chain_id)
    return f"{chain}:{address}" if chain and address else None


async def collect_dex(client: httpx.AsyncClient) -> tuple[dict[str, dict[str, Any]], bool]:
    """Boosts (latest + top) and profiles with their social links, keyed ``chain:address``. The bool says whether DexScreener answered."""
    out: dict[str, dict[str, Any]] = {}
    answered = False
    for path in ("/token-boosts/top/v1", "/token-boosts/latest/v1"):
        rows = await _get_json(client, path)
        if isinstance(rows, list):
            answered = True
            for r in rows:
                k = _key(r.get("chainId", ""), r.get("tokenAddress", ""))
                if k:
                    e = out.setdefault(k, {"boosts_active": 0, "boosts_total": 0, "links": {}})
                    e["boosts_total"] = max(e["boosts_total"], int(r.get("totalAmount") or r.get("amount") or 0))
                    e["boosts_active"] = e["boosts_total"]
                    if r.get("description"):
                        e["description"] = str(r["description"])[:200]
    profiles = await _get_json(client, "/token-profiles/latest/v1")
    if isinstance(profiles, list):
        answered = True
        for r in profiles:
            k = _key(r.get("chainId", ""), r.get("tokenAddress", ""))
            if not k:
                continue
            e = out.setdefault(k, {"boosts_active": 0, "boosts_total": 0, "links": {}})
            for link in r.get("links") or []:
                kind = (link.get("type") or link.get("label") or "").lower()
                if kind in ("twitter", "telegram", "website") and link.get("url"):
                    e["links"][kind] = link["url"]
            if r.get("description") and not e.get("description"):
                e["description"] = str(r["description"])[:200]
    return out, answered


async def add_post(session: AsyncSession, client: httpx.AsyncClient, url: str, chain: str, token: str, now: datetime | None = None) -> HypePost:
    """Start following an X post for a token. Raises ValueError with a clear reason when the link or the post is unusable."""
    parsed = parse_tweet_url(url)
    if not parsed:
        raise ValueError("That is not a link to an X post (expected x.com/<user>/status/<id>).")
    _, tweet_id = parsed
    existing = await session.scalar(select(HypePost).where(HypePost.tweet_id == tweet_id))
    if existing:
        raise ValueError("That post is already being followed.")
    count = len((await session.scalars(select(HypePost.id).where(HypePost.chain == chain, HypePost.token_address == token))).all())
    if count >= MAX_POSTS_PER_TOKEN:
        raise ValueError(f"At most {MAX_POSTS_PER_TOKEN} posts are followed per token.")
    data = await fetch_tweet(client, tweet_id)
    if data is None:
        raise ValueError("X did not serve that post (deleted, protected, or the public embed is blocked from this network).")
    now = now or datetime.now(UTC)
    posted = None
    try:
        posted = datetime.fromisoformat(str(data["posted_at"]).replace("Z", "+00:00")) if data.get("posted_at") else None
    except ValueError:
        pass
    post = HypePost(chain=chain, token_address=token, tweet_id=tweet_id, author=data.get("author") or parsed[0], text=(data.get("text") or "")[:600], posted_at=posted,
                    likes=data.get("likes"), replies=data.get("replies"), added_at=now, last_checked_at=now,
                    samples=[{"t": now.isoformat(), "likes": data.get("likes"), "replies": data.get("replies")}])
    session.add(post)
    await session.commit()
    return post


async def sample_posts(session: AsyncSession, client: httpx.AsyncClient, now: datetime | None = None, min_gap_minutes: float = 8) -> int:
    now = now or datetime.now(UTC)
    n = 0
    for p in (await session.scalars(select(HypePost))).all():
        if p.last_checked_at and now - _aware(p.last_checked_at) < timedelta(minutes=min_gap_minutes):
            continue
        data = await fetch_tweet(client, p.tweet_id)
        p.last_checked_at = now
        if data is None:
            p.status = "unavailable"
            continue
        p.status, p.likes, p.replies = "ok", data.get("likes"), data.get("replies")
        p.samples = [*(p.samples or [])[-(KEEP_SAMPLES - 1):], {"t": now.isoformat(), "likes": p.likes, "replies": p.replies}]
        n += 1
    await session.commit()
    return n


async def refresh(session: AsyncSession, client: httpx.AsyncClient, gmgn: Any = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    state, _ = await load_snapshot(session, STATE_KEY)
    state = state if isinstance(state, dict) else {}
    first_seen: dict[str, str] = dict(state.get("first_seen") or {})
    dex, dex_ok = await collect_dex(client)
    # The very first pass cannot know when a token started to be promoted, so it is stamped as "long ago" instead of "just now".
    stamp = now.isoformat() if state else (now - timedelta(days=2)).isoformat()
    for k in dex:
        first_seen.setdefault(k, stamp)
    ranks: dict[str, int] = {}
    gmgn_ok = False
    if gmgn is not None:
        try:
            per_chain: dict[str, int] = {}
            for row in await gmgn.market_hot_searches("5m", limit=30):
                chain, addr = row.get("chain"), row.get("address") or row.get("token_address")
                if chain and addr:
                    per_chain[chain] = per_chain.get(chain, 0) + 1                  # rank inside its own chain's list
                    ranks[f"{CHAINS.get(chain, chain)}:{addr}"] = per_chain[chain]
            gmgn_ok = True
        except Exception as exc:
            LOGGER.debug("hot searches unavailable: %s", type(exc).__name__)
    for k in ranks:
        first_seen.setdefault(k, stamp)
    names = dict(state.get("names") or {})
    wanted = [k for k in {*dex, *ranks} if k not in names][:10]
    for k in wanted:                                              # a few symbol lookups per pass for tokens the hot list does not know
        chain, addr = k.split(":", 1)
        dex_chain = next((c for c, v in CHAINS.items() if v == chain), chain)
        rows = await _get_json(client, f"/tokens/v1/{dex_chain}/{addr}")
        if isinstance(rows, list) and rows:
            names[k] = (rows[0].get("baseToken") or {}).get("symbol") or ""
    sampled = await sample_posts(session, client, now)
    cut = (now - timedelta(days=3)).isoformat()
    first_seen = {k: v for k, v in first_seen.items() if v >= cut or k in dex or k in ranks}
    await save_snapshot(session, STATE_KEY, {"at": now.isoformat(), "boosts": dex, "ranks": ranks, "first_seen": first_seen, "names": names, "seen": {"dexscreener": dex_ok, "gmgn_searches": gmgn_ok}})
    return {"dexscreener": dex_ok, "gmgn_searches": gmgn_ok, "tokens": len(dex), "ranked": len(ranks), "posts_sampled": sampled}


async def ranking(session: AsyncSession, now: datetime | None = None, limit: int = 50) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    state, _ = await load_snapshot(session, STATE_KEY)
    state = state if isinstance(state, dict) else {}
    boosts, ranks, first_seen, names = state.get("boosts") or {}, state.get("ranks") or {}, state.get("first_seen") or {}, state.get("names") or {}
    posts: dict[str, list[HypePost]] = {}
    for p in (await session.scalars(select(HypePost))).all():
        posts.setdefault(f"{p.chain}:{p.token_address}", []).append(p)
    hot, _ = await load_snapshot(session, "hot_tokens")
    hot_by = {f"{r.get('chain')}:{r.get('address')}": r for r in (hot or [])}
    seen = {"dexscreener": bool((state.get("seen") or {}).get("dexscreener")), "gmgn_searches": bool((state.get("seen") or {}).get("gmgn_searches")),
            "x_posts": bool(posts), "x_search": False}
    items = []
    for k in {*boosts, *ranks, *posts}:
        b = boosts.get(k) or {}
        tw = [{"engagement": hy.engagement(p.likes, p.replies), "velocity": hy.post_velocity(p.samples or []), "tweet_id": p.tweet_id, "author": p.author, "text": p.text,
               "likes": p.likes, "replies": p.replies, "status": p.status} for p in posts.get(k, [])]
        fresh = (now - datetime.fromisoformat(first_seen[k])).total_seconds() / 3600 if k in first_seen else None
        result = hy.score_hype({"boosts_active": b.get("boosts_active"), "fresh_boost_hours": fresh if b else None, "gmgn_rank": ranks.get(k), "links": b.get("links"), "tweets": tw, "seen": seen})
        chain, address = k.split(":", 1)
        h = hot_by.get(k) or {}
        items.append({"chain": chain, "address": address, "symbol": h.get("symbol") or names.get(k) or None, "market_cap_usd": h.get("market_cap_usd"), "liquidity_usd": h.get("liquidity_usd"),
                      "boosts_active": b.get("boosts_active"), "gmgn_rank": ranks.get(k), "links": b.get("links") or {}, "description": b.get("description"), "tweets": tw,
                      "first_seen_at": first_seen.get(k), **result})
    items.sort(key=lambda i: -i["score"])
    return {"updated_at": state.get("at"), "sources": seen, "items": items[:limit],
            "limits": ["X search cannot be read without an X API key, so organic X buzz is only seen for the posts someone asked the app to follow.",
                       "DexScreener boosts are paid promotion: a high score from boosts means someone is advertising, not that people are excited.",
                       "Not financial advice; hype often precedes dumps."]}
