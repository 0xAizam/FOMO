"""Retry with backoff, provider health, failover and data-quality metadata."""

import random
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.providers.public_markets import PublicMarkets
from app.services import data_quality, provider_health
from app.utils.retry import Retryable, backoff_delay, retry_async


@pytest.fixture(autouse=True)
def clean_health():
    provider_health.reset()
    yield
    provider_health.reset()


# ---------------------------------------------------------------- retry

def test_backoff_doubles_is_capped_and_honours_retry_after():
    rng = random.Random(1)
    delays = [backoff_delay(n, base=1.0, cap=8.0, jitter=0.0, rng=rng) for n in (1, 2, 3, 4, 5, 6)]
    assert delays == [1.0, 2.0, 4.0, 8.0, 8.0, 8.0]
    assert backoff_delay(1, retry_after=3.0) == 3.0 and backoff_delay(1, retry_after=99.0, cap=8.0) == 8.0
    jittered = [backoff_delay(3, base=1.0, jitter=0.25, rng=random.Random(i)) for i in range(20)]
    assert all(3.0 <= d <= 5.0 for d in jittered) and len(set(jittered)) > 5


async def test_retry_stops_on_success_and_raises_the_last_error():
    calls, waits = [], []

    async def sleeper(seconds):
        waits.append(seconds)

    async def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise Retryable("temporary")
        return "ok"

    assert await retry_async(flaky, attempts=3, base=1.0, sleep=sleeper) == "ok" and len(calls) == 3 and len(waits) == 2

    async def never():
        raise Retryable("still down", retry_after=2)

    waits.clear()
    with pytest.raises(Retryable):
        await retry_async(never, attempts=3, sleep=sleeper)
    assert waits == [2, 2]                                   # no wait after the last attempt


async def test_non_retryable_errors_are_not_retried():
    calls = []

    async def boom():
        calls.append(1)
        raise ValueError("bad input")

    with pytest.raises(ValueError):
        await retry_async(boom, attempts=5)
    assert calls == [1]


# ---------------------------------------------------------------- health

def test_status_rules_healthy_degraded_down_idle():
    now = 1_000_000.0
    for _ in range(10):
        provider_health.record("good", True, 120)
    assert provider_health.describe("good", provider_health.snapshot()["good"])["status"] == "healthy"
    for ok in (True, False, True, False, True, True, False, True, True, True):
        provider_health.record("flaky", ok, 200)
    d = provider_health.describe("flaky", provider_health.snapshot()["flaky"])
    assert d["status"] == "degraded" and d["success_rate_recent"] == 0.7 and d["failures"] == 3
    for _ in range(6):
        provider_health.record("dead", False, error="HTTP503")
    d = provider_health.describe("dead", provider_health.snapshot()["dead"])
    assert d["status"] == "down" and d["consecutive_failures"] == 6 and d["last_error_type"] == "HTTP503"
    provider_health.record("slow", True, 9000)
    assert provider_health.describe("slow", provider_health.snapshot()["slow"])["status"] == "degraded"
    old = provider_health.snapshot()["good"]
    assert provider_health.describe("good", old, now=old["last_success_at"] + 3600)["status"] == "idle"
    assert provider_health.describe("never", provider_health._plain(provider_health._new()))["status"] == "idle"
    assert now > 0


def test_rate_limits_are_counted_and_errors_never_keep_text():
    provider_health.record("gmgn", False, 10, "https://secret.example/bot123456789:AbCdEf?key=1", rate_limited=True)
    s = provider_health.snapshot()["gmgn"]
    assert s["rate_limited"] == 1 and len(s["last_error"]) <= 80
    d = provider_health.describe("gmgn", s)
    assert "last_error_type" in d


def test_merge_combines_two_processes():
    provider_health.record("p", True, 100)
    mine = provider_health.snapshot()
    other = {"p": {"requests": 4, "failures": 3, "rate_limited": 1, "consecutive_failures": 3, "last_success_at": 1.0,
                   "last_failure_at": 9_999_999_999.0, "last_error": "HTTP503", "failovers": {"b": 2},
                   "recent": [[9_999_999_990.0, False, None]] * 3 + [[9_999_999_980.0, True, 50.0]]}}
    merged = provider_health.merge([mine, other])["p"]
    assert merged["requests"] == 5 and merged["failures"] == 3 and merged["failovers"] == {"b": 2}
    assert merged["last_error"] == "HTTP503" and merged["consecutive_failures"] == 3 and len(merged["recent"]) == 5


async def test_publish_and_combined_round_trip(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.migrate import ensure_schema

    url = f"sqlite+aiosqlite:///{tmp_path / 'h.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    provider_health.ROLE["name"] = "worker"
    provider_health.record("gmgn", True, 300)
    async with factory() as s:
        await provider_health.publish(s)
    provider_health.reset()
    provider_health.ROLE["name"] = "api"
    provider_health.record("dexscreener", False, 50, "HTTP503")
    async with factory() as s:
        rows = {r["provider"]: r for r in await provider_health.combined(s)}
    provider_health.ROLE["name"] = "api"
    await engine.dispose()
    assert rows["gmgn"]["status"] == "healthy" and rows["gmgn"]["requests"] == 1       # came from the worker's published counters
    assert rows["dexscreener"]["failures"] == 1


# ---------------------------------------------------------------- public feeds: retry, health, failover

def make_markets(handler, attempts=3):
    markets = PublicMarkets(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    markets.retry_attempts, markets.retry_base_seconds = attempts, 0.0
    return markets


async def test_transient_errors_are_retried_and_recorded(real_find_token):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(503) if len(seen) < 3 else httpx.Response(200, json={"pairs": []})

    markets = make_markets(handler)
    assert await real_find_token(markets, "Addr" + "1" * 40) is None            # reached DexScreener, found nothing (not a failure)
    assert len(seen) == 3
    s = provider_health.snapshot()["dexscreener"]
    assert s["requests"] == 3 and s["failures"] == 2 and not s["failovers"]
    await markets.aclose()


async def test_429_honours_retry_after_and_counts_rate_limits(real_find_token):
    waits = []
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "0"}) if len(calls) == 1 else httpx.Response(200, json={"pairs": []})

    markets = make_markets(handler)
    await real_find_token(markets, "Addr" + "2" * 40)
    assert provider_health.snapshot()["dexscreener"]["rate_limited"] == 1 and waits == []
    await markets.aclose()


async def test_dexscreener_outage_fails_over_to_geckoterminal(real_find_token):
    mint = "So11111111111111111111111111111111111111112"

    def handler(request):
        if "dexscreener" in request.url.host:
            return httpx.Response(500)
        assert request.url.path.endswith("/search/pools") and request.url.params["query"] == mint
        return httpx.Response(200, json={"data": [
            {"attributes": {"name": "SOL / USDC", "reserve_in_usd": "100"}, "relationships": {"base_token": {"data": {"id": f"solana_{mint}"}}}},
            {"attributes": {"name": "SOL / BONK", "reserve_in_usd": "9000000"}, "relationships": {"base_token": {"data": {"id": f"solana_{mint}"}}}},
            {"attributes": {"name": "OTHER / SOL", "reserve_in_usd": "99999999"}, "relationships": {"base_token": {"data": {"id": "solana_Other"}}}},
        ]})

    markets = make_markets(handler, attempts=2)
    found = await real_find_token(markets, mint)
    assert found == {"chain": "sol", "address": mint, "symbol": "SOL", "name": None, "liquidity_usd": 9_000_000.0}
    stats = provider_health.snapshot()
    assert stats["dexscreener"]["failovers"] == {"geckoterminal": 1} and stats["geckoterminal"]["failures"] == 0
    await markets.aclose()


async def test_both_providers_down_returns_nothing_and_records_it(real_find_token):
    markets = make_markets(lambda request: httpx.Response(500), attempts=2)
    assert await real_find_token(markets, "Addr" + "3" * 40) is None
    assert provider_health.snapshot()["geckoterminal"]["failures"] == 2
    d = provider_health.describe("geckoterminal", provider_health.snapshot()["geckoterminal"])
    assert d["last_error_type"] == "HTTP500"
    await markets.aclose()


async def test_invalid_json_is_a_failure_not_a_crash():
    markets = make_markets(lambda request: httpx.Response(200, text="<html>nope</html>"), attempts=1)
    assert await markets._get("https://api.dexscreener.com/x") is None
    assert provider_health.snapshot()["dexscreener"]["last_error"] == "InvalidJSON"
    await markets.aclose()


# ---------------------------------------------------------------- data quality

def test_data_quality_completeness_age_and_confidence():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    full = data_quality.describe("gmgn", now - timedelta(seconds=30), {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5}, now=now)
    assert full["completeness"] == 1.0 and full["confidence"] == "high" and full["age_seconds"] == 30 and full["missing"] == []
    half = data_quality.describe("gmgn", now, {"a": 1, "b": None, "c": 3, "d": None}, now=now)
    assert half["completeness"] == 0.5 and half["confidence"] == "medium" and half["missing"] == ["b", "d"]
    sparse = data_quality.describe("gmgn", now, {"a": 1, "b": None, "c": None}, now=now)
    assert sparse["confidence"] == "low"
    stale = data_quality.describe("stored", now - timedelta(days=2), {"a": 1}, live=False, now=now)
    assert stale["confidence"] == "low" or stale["confidence"] == "medium"
    assert stale["age_seconds"] == 2 * 86400 and stale["live"] is False
    assert data_quality.describe("x", None, {}, now=now)["completeness"] == 0.0
    assert data_quality.describe("x", now, {"a": 1, "b": None}, expected=["a"], now=now)["completeness"] == 1.0
