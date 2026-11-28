from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import EarlyEntry, SmartMoneyTrade, TokenMeta, Wallet, WalletTrade
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import early_entries as ee

NOW = datetime.now(UTC).replace(microsecond=0)
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,robinhood",
                    early_entry_budget=5, early_entry_window_hours=24)


class FakeClient(GmgnClient):
    def __init__(self, created=None, candles=None, rate_limited=False):
        super().__init__(auto_install=False)
        self.created, self.candle_fn, self.rate_limited = created or {}, candles, rate_limited
        self.info_calls, self.kline_calls = [], []

    async def token_info(self, chain, address):
        self.info_calls.append(address)
        if self.rate_limited:
            raise GmgnProviderError("GMGN rate limit active: wait 10s")
        stamp = self.created.get(address)
        return {"symbol": address[:4], "name": address, "creation_timestamp": int(stamp.timestamp()) if stamp else None}

    async def market_kline(self, chain, address, resolution="1m", since=None, until=None):
        self.kline_calls.append((address, resolution, since, until))
        if self.rate_limited:
            raise GmgnProviderError("GMGN rate limit active: wait 10s")
        step = {"5m": 300, "15m": 900}[resolution]
        return self.candle_fn(since, until, step) if self.candle_fn else []


def rising(price0, price1):
    """Candle factory: price moves linearly from price0 to price1 between since and until."""
    def make(since, until, step):
        rows, t = [], int(since)
        span = max(until - since, 1)
        while t + step <= until:
            a = price0 + (price1 - price0) * (t - since) / span
            b = price0 + (price1 - price0) * (t + step - since) / span
            rows.append({"time": t * 1000, "open": str(a), "close": str(b), "high": str(max(a, b)),
                         "low": str(min(a, b)), "volume": "1"})
            t += step
        return rows
    return make


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'ee.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def smt(key, wallet, token, minutes_ago, price=0.01, usd=100.0, side="buy", chain="sol"):
    return SmartMoneyTrade(trade_key=key, chain=chain, source="smartmoney", wallet=wallet, side=side, token_address=token,
                           token_symbol=token[:4], price_usd=price, amount_usd=usd,
                           traded_at=NOW - timedelta(minutes=minutes_ago))


async def test_only_buys_of_young_tokens_become_entries_and_the_first_buy_counts(factory):
    created = {"TokNEW1": NOW - timedelta(hours=30, minutes=10), "TokOLD1": NOW - timedelta(days=60)}
    async with factory() as s:
        s.add_all([
            smt("a", "w1", "TokNEW1", 29 * 60 + 50),            # 20 min after creation: early
            smt("b", "w1", "TokNEW1", 28 * 60),                 # a later buy by the same wallet: not a new entry
            smt("c", "w2", "TokNEW1", 6 * 60),                  # ~24h after creation limit? created 30h10m ago, buy 6h ago = 24h10m after -> too late
            smt("d", "w3", "TokOLD1", 50),                      # old token: not early
            smt("e", "w4", "TokUNK1", 50),                      # creation time unknown: never early
        ])
        await s.commit()
        client = FakeClient(created=created)
        result = await ee.discover_entries(s, SETTINGS, client, budget=10)
        assert result["created"] == 1
        (entry,) = (await s.scalars(select(EarlyEntry))).all()
        assert (entry.wallet, entry.token_address, entry.kind, entry.status) == ("w1", "TokNEW1", "entry", "pending")
        assert entry.delay_seconds == 20 * 60 and float(entry.price_usd) == 0.01
        metas = {m.address: m.created_at for m in (await s.scalars(select(TokenMeta))).all()}
        assert metas["TokUNK1"] is None and metas["TokOLD1"] is not None  # unknown stays unknown
        # running again finds nothing new and asks the provider for nothing new
        client.info_calls.clear()
        again = await ee.discover_entries(s, SETTINGS, client, budget=10)
        assert again["created"] == 0 and client.info_calls == []


async def test_discovery_stops_on_a_rate_limit_and_retries_later(factory):
    async with factory() as s:
        s.add(smt("a", "w1", "TokNEW1", 30))
        await s.commit()
        limited = FakeClient(rate_limited=True)
        assert (await ee.discover_entries(s, SETTINGS, limited, budget=5))["created"] == 0
        ok = FakeClient(created={"TokNEW1": NOW - timedelta(hours=1)})
        # the trade was not marked as handled, so the next pass picks it up
        assert (await ee.discover_entries(s, SETTINGS, ok, budget=5))["created"] == 1


async def test_entries_mature_step_by_step_without_peeking(factory):
    async with factory() as s:
        entry_at = NOW - timedelta(hours=7)
        s.add(EarlyEntry(kind="entry", chain="sol", wallet="w1", token_address="TokNEW1", token_symbol="NEW1",
                         token_created_at=entry_at - timedelta(minutes=5), event_at=entry_at, delay_seconds=300,
                         price_usd=1.0, usd_size=100, status="pending"))
        await s.commit()
        client = FakeClient(candles=rising(1.0, 3.0))
        result = await ee.evaluate_pending(s, client, SETTINGS, budget=3, now=NOW)
        assert result["updated"] == 1 and len(client.kline_calls) == 1
        _, resolution, since, until = client.kline_calls[0]
        assert resolution == "15m" and since == int(entry_at.timestamp()) and until <= int(NOW.timestamp())
        entry = (await s.scalars(select(EarlyEntry))).one()
        assert entry.status == "partial"                      # 1h and 6h matured, 24h has not
        assert entry.price_1h is not None and entry.price_6h is not None and entry.price_24h is None
        assert float(entry.price_6h) > float(entry.price_1h) > 1.0
        assert entry.score is not None and 0 < float(entry.score) <= 100
        assert entry.evaluated_through <= NOW.replace(tzinfo=None) or entry.evaluated_through.replace(tzinfo=UTC) <= NOW
        # 20 hours later the last horizon matures and the entry completes
        later = NOW + timedelta(hours=20)
        await ee.evaluate_pending(s, FakeClient(candles=rising(1.0, 3.0)), SETTINGS, budget=3, now=later)
        entry = (await s.scalars(select(EarlyEntry))).one()
        assert entry.status == "complete" and entry.price_24h is not None
        d = ee.entry_dict(entry)
        assert d["return_24h"] is not None and d["max_gain_after"] is not None and d["max_drawdown_after"] is not None


async def test_fresh_events_and_missing_candles_are_left_alone_or_closed_as_nodata(factory):
    async with factory() as s:
        s.add(EarlyEntry(kind="entry", chain="sol", wallet="w1", token_address="TokFRESH", event_at=NOW - timedelta(minutes=3),
                         price_usd=1.0, status="pending", delay_seconds=1))
        s.add(EarlyEntry(kind="entry", chain="sol", wallet="w2", token_address="TokDEAD", event_at=NOW - timedelta(days=4),
                         price_usd=1.0, status="pending", delay_seconds=1))
        await s.commit()
        client = FakeClient(candles=None)  # the provider returns no candles
        await ee.evaluate_pending(s, client, SETTINGS, budget=5, now=NOW)
        rows = {e.token_address: e for e in (await s.scalars(select(EarlyEntry))).all()}
        assert rows["TokFRESH"].status == "pending" and all(c[0] != "TokFRESH" for c in client.kline_calls)
        assert rows["TokDEAD"].status == "nodata"  # given up instead of retrying forever


async def test_rate_limit_stops_evaluation(factory):
    async with factory() as s:
        for i in range(3):
            s.add(EarlyEntry(kind="entry", chain="sol", wallet=f"w{i}", token_address=f"Tok{i}", event_at=NOW - timedelta(hours=2),
                             price_usd=1.0, status="pending", delay_seconds=1))
        await s.commit()
        client = FakeClient(rate_limited=True)
        result = await ee.evaluate_pending(s, client, SETTINGS, budget=5, now=NOW)
        assert result["updated"] == 0 and len(client.kline_calls) == 1  # stopped at the first refusal


async def test_exits_are_found_for_fully_closed_positions_and_labelled(factory):
    async with factory() as s:
        wallet = Wallet(chain="sol", address="WalletX", source="smartmoney", last_activity_sync_at=NOW)
        s.add(wallet)

        def wt(key, side, qty, usd, hours_ago, token="TokX"):
            return WalletTrade(trade_key=key, chain="sol", wallet="WalletX", token_address=token, token_symbol="TX", side=side,
                               token_amount=qty, price_usd=usd / qty, usd_value=usd, fee_usd=0,
                               traded_at=NOW - timedelta(hours=hours_ago))

        s.add_all([wt("1", "buy", 100, 100, 10), wt("2", "sell", 100, 250, 8),                    # fully exited, $250
                   wt("3", "buy", 100, 100, 10, "TokY"), wt("4", "sell", 50, 120, 8, "TokY"),    # still holding half
                   wt("5", "buy", 10, 10, 10, "TokZ"), wt("6", "sell", 10, 15, 8, "TokZ")])      # exit too small ($15)
        await s.commit()
        assert await ee.discover_exits(s, SETTINGS) == 1
        assert await ee.discover_exits(s, SETTINGS) == 0
        (exit_row,) = (await s.scalars(select(EarlyEntry))).all()
        assert exit_row.kind == "exit" and exit_row.token_address == "TokX" and float(exit_row.price_usd) == 2.5
        # the price then falls 60%: the wallet exited before a dump
        await ee.evaluate_pending(s, FakeClient(candles=rising(2.5, 1.0)), SETTINGS, budget=3, now=NOW)
        row = (await s.scalars(select(EarlyEntry))).one()
        d = ee.entry_dict(row)
        assert d["label"] == "exited_before_dump" and d["max_drawdown_after"] <= -0.3 and row.score is not None


async def test_wallet_summary_scores_only_after_enough_evaluated_entries(factory):
    async with factory() as s:
        for i in range(4):
            s.add(EarlyEntry(kind="entry", chain="sol", wallet="w1", token_address=f"T{i}", event_at=NOW - timedelta(days=2 + i),
                             delay_seconds=120, price_usd=1.0, price_24h=3.0, max_price_after=3.5, min_price_after=0.9,
                             score=85 if i < 3 else None, status="complete"))
        s.add(EarlyEntry(kind="exit", chain="sol", wallet="w1", token_address="T9", event_at=NOW - timedelta(days=1),
                         price_usd=2.0, max_price_after=2.1, min_price_after=0.8, status="complete", score=100))
        await s.commit()
        summary = await ee.wallet_entry_summary(s, "sol", "w1")
        assert summary["entries_total"] == 4 and summary["entries_scored"] == 3 and summary["score"] is not None
        assert 50 < summary["score"] < 85 and summary["hit_rate"] == 1.0
        assert summary["exits_total"] == 1 and summary["exits_before_dump"] == 1
        early_only = await ee.wallet_entry_summary(s, "sol", "w1", as_of=NOW - timedelta(days=4))
        assert early_only["score"] is None  # as of 4 days ago fewer than 3 entries existed


async def test_run_pass_is_a_no_op_when_disabled(factory):
    off = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", wallet_intel_enabled=False)
    async with factory() as s:
        assert await ee.run_pass(s, off, FakeClient()) == {"created": 0, "updated": 0, "requests": 0}
