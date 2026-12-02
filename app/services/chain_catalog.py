"""Complete token list for the chains GMGN does not cover (Elysium): every token GeckoTerminal lists, refreshed in the background.

GMGN gives smart money, holders and wallets for the other chains. Elysium only has public market feeds, so the list is built from
GeckoTerminal's pools (the deepest pool of each token) and the newest pools, and kept in one stored snapshot per chain.
Nothing here is invented: a number GeckoTerminal does not report stays empty.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.providers.public_markets import PublicMarkets
from app.services.smart_money import load_snapshot, save_snapshot

KEY = "chain_catalog"


def catalog_chains(settings: Settings) -> list[str]:
    """Chains in use that GMGN does not support."""
    gmgn = set(settings.gmgn_chain_list)
    return [c for c in settings.chain_list if c not in gmgn]


async def refresh(session: AsyncSession, public: PublicMarkets, settings: Settings, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    state, _ = await load_snapshot(session, KEY)
    state = dict(state or {})
    counts: dict[str, int] = {}
    for chain in catalog_chains(settings):
        rows = await public.gecko_catalog(chain)
        if not rows:  # a failed fetch keeps the previous list instead of emptying it
            counts[chain] = len((state.get(chain) or {}).get("tokens", []))
            continue
        known = {t["address"].lower(): t.get("first_seen") for t in (state.get(chain) or {}).get("tokens", [])}
        first_run = not known
        for row in rows:
            # the first run cannot tell which tokens are new, so none is marked new
            addr = row["address"].lower()
            # a known token keeps what it had (None = was already there at the first run); only a token never listed before is new
            row["first_seen"] = known[addr] if addr in known else (None if first_run else now.isoformat())
        state[chain] = {"at": now.isoformat(), "tokens": rows}
        counts[chain] = len(rows)
    await save_snapshot(session, KEY, state)
    return counts


async def tokens(session: AsyncSession, chain: str, limit: int = 200, min_liquidity: float = 0, query: str | None = None) -> dict[str, Any]:
    state, _ = await load_snapshot(session, KEY)
    entry = (state or {}).get(chain) or {}
    rows = [t for t in entry.get("tokens", []) if (t.get("liquidity_usd") or 0) >= min_liquidity]
    if query:
        q = query.lower()
        rows = [t for t in rows if q in str(t.get("symbol") or "").lower() or q in t["address"].lower()]
    return {"chain": chain, "updated_at": entry.get("at"), "total": len(rows), "tokens": rows[:limit]}
