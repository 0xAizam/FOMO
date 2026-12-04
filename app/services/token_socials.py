"""The X (Twitter), website and Telegram links a token lists about itself, for the Telegram messages.

Read from DexScreener (free, every chain the app follows, up to 30 tokens per request) and kept in memory for a few hours, so
a message that mentions a token several times costs one request. ``token_links`` in the Telegram formatter reads this cache
(synchronously); the code that builds a message calls ``prefetch`` first. A token with no links, or a failed lookup, simply
gets no extra line: nothing is guessed."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from typing import Any

LOGGER = logging.getLogger(__name__)
TTL_SECONDS = 6 * 3600
MISS_SECONDS = 30 * 60            # a token without links is asked again after half an hour (projects add them later)
_cache: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}


def _key(chain: str | None, address: str | None) -> tuple[str, str]:
    return (chain or "", (address or "").lower())


def clean_url(url: Any) -> str | None:
    """Only plain http(s) links are ever shown."""
    text = str(url or "").strip()
    return text if text.lower().startswith(("https://", "http://")) and len(text) < 300 and " " not in text else None


def x_url(value: Any) -> str | None:
    """A handle (``@name`` / ``name``) or an x.com / twitter.com link -> https://x.com/..."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.lower().startswith(("http://", "https://")):
        return clean_url(text.replace("://twitter.com", "://x.com").replace("://www.twitter.com", "://x.com").replace("://www.x.com", "://x.com"))
    handle = text.lstrip("@").strip("/")
    return f"https://x.com/{handle}" if handle.replace("_", "").isalnum() and len(handle) <= 30 else None


def from_dexscreener_info(info: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in (info or {}).get("socials") or []:
        kind, url = str(item.get("type") or "").lower(), item.get("url")
        if kind in ("twitter", "x") and "x" not in out and (link := x_url(url)):
            out["x"] = link
        elif kind == "telegram" and "telegram" not in out and (link := clean_url(url)):
            out["telegram"] = link
    for item in (info or {}).get("websites") or []:
        if (link := clean_url(item.get("url"))) and "website" not in out:
            out["website"] = link
    return out


def from_gmgn_links(links: dict[str, Any] | None) -> dict[str, str]:
    """The ``links`` GMGN returns with a token (twitter_username, website, telegram)."""
    out: dict[str, str] = {}
    links = links or {}
    if link := x_url(links.get("twitter_username") or links.get("twitter")):
        out["x"] = link
    if link := clean_url(links.get("website")):
        out["website"] = link
    if link := clean_url(links.get("telegram")):
        out["telegram"] = link
    return out


def remember(chain: str | None, address: str | None, links: dict[str, str]) -> None:
    if address and links:
        _cache[_key(chain, address)] = (time.time() + TTL_SECONDS, dict(links))


def cached(chain: str | None, address: str | None) -> dict[str, str]:
    hit = _cache.get(_key(chain, address))
    return dict(hit[1]) if hit and hit[0] > time.time() else {}


async def prefetch(items: Iterable[tuple[str | None, str | None]], timeout: float = 8.0) -> None:
    """Look up the links of the tokens not cached yet (one DexScreener request per chain). Never raises."""
    from app.providers.public_markets import PublicMarkets

    wanted: dict[str, list[str]] = {}
    now = time.time()
    for chain, address in items:
        if not chain or not address:
            continue
        hit = _cache.get(_key(chain, address))
        if hit and hit[0] > now:                      # known (or known to have none) and not expired
            continue
        if address not in wanted.setdefault(chain, []):
            wanted[chain].append(address)
    if not wanted:
        return
    public = PublicMarkets(timeout_seconds=min(timeout, 10))
    try:
        for chain, addresses in wanted.items():
            for i in range(0, len(addresses), 30):
                batch = addresses[i:i + 30]
                found = await asyncio.wait_for(public.token_socials(chain, batch), timeout)
                for address in batch:
                    links = found.get(address.lower()) if found is not None else None
                    if links:
                        _cache[_key(chain, address)] = (time.time() + TTL_SECONDS, links)
                    elif found is not None:   # DexScreener answered: this token lists no links (yet)
                        _cache[_key(chain, address)] = (time.time() + MISS_SECONDS, {})
    except Exception as exc:
        LOGGER.debug("token links unavailable: %s", exc)
    finally:
        await public.aclose()
