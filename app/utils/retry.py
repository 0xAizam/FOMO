"""Retry with exponential backoff and jitter for transient provider errors."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable


class Retryable(Exception):
    """Raised by a call to say 'transient, try again'; ``retry_after`` (seconds) honours a provider's Retry-After."""

    def __init__(self, message: str = "", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def backoff_delay(attempt: int, base: float = 0.5, cap: float = 8.0, jitter: float = 0.25, retry_after: float | None = None,
                  rng: random.Random | None = None) -> float:
    """Delay before retry number ``attempt`` (1-based): base * 2^(attempt-1), capped, with +-jitter; Retry-After wins (capped)."""
    if retry_after is not None:
        return min(max(retry_after, 0.0), cap)
    delay = min(base * 2 ** (attempt - 1), cap)
    spread = delay * jitter
    return max(0.0, delay + (rng or random).uniform(-spread, spread))


async def retry_async[T](call: Callable[[], Awaitable[T]], attempts: int = 3, base: float = 0.5, cap: float = 8.0,
                      sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> T:
    """Run ``call``; on ``Retryable`` wait and try again, up to ``attempts`` tries. The last error is re-raised."""
    for attempt in range(1, attempts + 1):
        try:
            return await call()
        except Retryable as exc:
            if attempt == attempts:
                raise
            await sleep(backoff_delay(attempt, base, cap, retry_after=exc.retry_after))
    raise RuntimeError("unreachable")  # pragma: no cover
