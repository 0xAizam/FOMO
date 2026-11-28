"""Hard safety gate: honeypots and other scam patterns never reach the lists or alerts.

Thresholds follow GMGN's own "Token Quick Scoring Card" (danger column). A token is

* ``blocked``     - at least one hard-stop condition (honeypot, high tax, rug risk, ...)
* ``ok``          - security data was checked and nothing tripped
* ``unverified``  - no security data available (not on GMGN, or lookup budget used up)

Trending rows already carry security fields; tokens that only came from public feeds or
smart-money trades are verified with one ``gmgn-cli token security`` call and the verdict
is cached, so each token costs at most one lookup per ``safety_cache_minutes``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services.smart_money import BLOCKED_TTL_SECONDS, SECURITY_KEY, load_snapshot, save_snapshot

LOGGER = logging.getLogger(__name__)

MAX_CACHE_ENTRIES = 3000


@dataclass
class Verdict:
    status: str  # ok | blocked | unverified
    reasons: list[str] = field(default_factory=list)


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"yes", "true", "1"}
    return bool(value) and value is not None


def _fraction(value: Any) -> float | None:
    """Tax / ratio fields arrive as '0.03' (3 %) or sometimes as a percent."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number / 100 if number > 1 else number


def cache_key(chain: str, address: str) -> str:
    return f"{chain}:{address if chain == 'sol' else address.lower()}"


def normalize_security(raw: dict[str, Any]) -> dict[str, Any]:
    """Map a `gmgn-cli token security` payload onto the candidate field names."""
    mapping = {
        "is_honeypot": raw.get("is_honeypot"), "honeypot": raw.get("honeypot"),
        "can_not_sell": raw.get("can_not_sell"),
        "is_blacklist": raw.get("is_blacklist"), "blacklist": raw.get("blacklist"),
        "buy_tax": raw.get("buy_tax"), "sell_tax": raw.get("sell_tax"),
        "renounced_mint": raw.get("renounced_mint"),
        "renounced_freeze_account": raw.get("renounced_freeze_account"),
        "top10_holder_rate": raw.get("top_10_holder_rate"),
        "rug_ratio": raw.get("rug_ratio"), "is_wash_trading": raw.get("is_wash_trading"),
        "open_source": raw.get("open_source"), "owner_renounced": raw.get("owner_renounced"),
        "burn_status": raw.get("burn_status"), "creator_token_status": raw.get("creator_token_status"),
    }
    return {k: v for k, v in mapping.items() if v is not None}


def evaluate(chain: str, fields: dict[str, Any], settings: Settings) -> Verdict:
    """Decide from whatever security fields are present."""
    reasons: list[str] = []
    if _truthy(fields.get("is_honeypot")) or _truthy(fields.get("honeypot")) or _truthy(fields.get("can_not_sell")):
        reasons.append("honeypot")
    if _truthy(fields.get("is_blacklist")) or _truthy(fields.get("blacklist")):
        reasons.append("blacklist function")
    for side in ("buy", "sell"):
        tax = _fraction(fields.get(f"{side}_tax"))
        if tax is not None and tax > settings.safety_max_tax:
            reasons.append(f"{side} tax {tax:.0%}")
    rug = fields.get("rug_ratio")
    if isinstance(rug, (int, float)) and rug > settings.safety_max_rug_ratio:
        reasons.append(f"rug risk {rug:.0%}")
    if fields.get("is_wash_trading") is True:
        reasons.append("wash trading")
    if chain == "sol":
        for key, label in (("renounced_mint", "mint authority active"),
                           ("renounced_freeze_account", "freeze authority active")):
            value = fields.get(key)
            if value is not None and (value is False or value == 0):
                reasons.append(label)
    top10 = _fraction(fields.get("top10_holder_rate"))
    if top10 is not None and top10 > settings.safety_max_top10:
        reasons.append(f"top10 hold {top10:.0%}")
    bundler = fields.get("bundler_rate")
    if isinstance(bundler, (int, float)) and bundler > settings.safety_max_bundler:
        reasons.append(f"bundlers {bundler:.0%}")
    snipers = fields.get("sniper_count")
    if isinstance(snipers, int) and snipers > settings.safety_max_snipers:
        reasons.append(f"{snipers} snipers")
    liquidity = fields.get("liquidity_usd")
    if isinstance(liquidity, (int, float)) and liquidity < settings.discovery_min_liquidity_usd:
        reasons.append(f"liquidity ${liquidity:,.0f}")
    if reasons:
        return Verdict("blocked", reasons)
    verified = any(fields.get(k) is not None for k in ("is_honeypot", "honeypot", "rug_ratio"))
    return Verdict("ok" if verified else "unverified")


class SafetyChecker:
    """Applies `evaluate` with a persistent cache and a per-cycle lookup budget."""

    def __init__(self, session: AsyncSession, settings: Settings, client: GmgnClient | None,
                 lookups: int | None = None) -> None:
        self.session, self.settings, self.client = session, settings, client
        self.budget = settings.safety_lookups_per_cycle if lookups is None else lookups
        self.cache: dict[str, dict[str, Any]] = {}
        self.lookups_used = 0
        self.dirty = False

    async def load(self) -> None:
        stored, _ = await load_snapshot(self.session, SECURITY_KEY)
        now = time.time()
        ttl = self.settings.safety_cache_minutes * 60
        self.cache = {
            k: v for k, v in (stored or {}).items()
            if now - v.get("ts", 0) < (BLOCKED_TTL_SECONDS if v.get("status") == "blocked" else ttl)
        }

    async def save(self) -> None:
        if not self.dirty:
            return
        entries = sorted(self.cache.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)
        await save_snapshot(self.session, SECURITY_KEY, dict(entries[:MAX_CACHE_ENTRIES]))
        self.dirty = False

    def _store(self, key: str, verdict: Verdict) -> None:
        self.cache[key] = {"status": verdict.status, "reasons": verdict.reasons, "ts": time.time()}
        self.dirty = True

    async def check(self, candidate: dict[str, Any]) -> Verdict:
        chain, address = candidate["chain"], candidate["address"]
        key = cache_key(chain, address)
        cached = self.cache.get(key)
        if cached and cached["status"] == "blocked":
            return Verdict("blocked", cached["reasons"])
        verdict = evaluate(chain, candidate, self.settings)
        if verdict.status != "unverified":
            self._store(key, verdict)
            return verdict
        if cached and cached["status"] == "ok":
            return Verdict("ok", cached.get("reasons", []))
        if (
            self.client is None or chain not in self.settings.gmgn_chain_list
            or self.lookups_used >= self.budget
        ):
            return verdict
        self.lookups_used += 1
        try:
            raw = await self.client.token_security(chain, address)
        except GmgnProviderError as exc:
            LOGGER.warning("security lookup %s failed: %s", key, exc)
            return verdict
        if not isinstance(raw, dict):
            return verdict
        merged = {**normalize_security(raw), **{k: v for k, v in candidate.items() if v is not None}}
        # a payload we could read is verification even when GMGN leaves is_honeypot empty
        merged.setdefault("honeypot", raw.get("honeypot", 0) if "honeypot" in raw else None)
        verdict = evaluate(chain, merged, self.settings)
        self._store(key, verdict)
        return verdict
