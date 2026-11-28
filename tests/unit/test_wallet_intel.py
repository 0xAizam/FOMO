import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import (
    SmartMoneyTrade,
    Wallet,
    WalletPerformance,
    WalletPosition,
    WalletSnapshot,
    WalletTrade,
)
from app.providers.gmgn import GmgnClient
from app.services import wallet_intel as wi

W = "WalletAAAA" + "1" * 30
NOW = int(time.time())


def activity(i, event="buy", token="Tok1", symbol="TK", amount=100.0, usd=10.0, ago=3600, gas=0.01, dex=0.02, **kw):
    return {"wallet": W, "chain": "sol", "tx_hash": f"tx{i}", "timestamp": NOW - ago, "event_type": event,
            "token": {"address": token, "symbol": symbol}, "token_amount": str(amount), "cost_usd": str(usd),
            "price_usd": str(usd / amount), "gas_usd": str(gas), "dex_usd": str(dex), "from_address": kw.get("src", ""),
            "to_address": kw.get("dst", ""), "launchpad": "pump"}


class FakeClient(GmgnClient):
    """Serves activity pages of 3 rows (newest first) from a list, like the real API (cursor = offset)."""

    def __init__(self, rows=None, profits=None, stats=None, holdings=None, page=3):
        super().__init__(auto_install=False)
        self.rows, self.page, self.calls = rows or [], page, []
        self.profits, self.stats, self.holdings = profits or {}, stats or {}, holdings or []

    async def portfolio_activity_page(self, chain, wallet, cursor=None, limit=50, types=()):
        self.calls.append(("activity", cursor))
        start = int(cursor or 0)
        chunk = self.rows[start:start + self.page]
        nxt = str(start + self.page) if start + self.page < len(self.rows) else None
        return chunk, nxt

    async def portfolio_profits(self, chain, wallets, period="all"):
        self.calls.append(("profits", period, tuple(wallets)))
        return [{"wallet_address": w, **self.profits.get(period, {})} for w in wallets if self.profits.get(period)]

    async def portfolio_stats_one(self, chain, wallet, period="30d"):
        self.calls.append(("stats", period))
        return self.stats.get(period, {})

    async def portfolio_holdings_page(self, chain, wallet, cursor=None, limit=50):
        self.calls.append(("holdings", cursor))
        return self.holdings, None


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'wi.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def make_wallet(factory, chain="sol", tracked=False, **kw):
    async with factory() as s:
        w = Wallet(chain=chain, address=W if chain == "sol" else W.lower(), tracked=tracked, source="smartmoney", **kw)
        s.add(w)
        await s.commit()
        await s.refresh(w)
        return w


def test_activity_rows_become_trades_with_fees_and_counterparties():
    buy = wi.activity_to_trade("sol", W, activity(1))
    assert buy["side"] == "buy" and float(buy["fee_usd"]) == pytest.approx(0.03) and float(buy["usd_value"]) == 10.0
    assert buy["traded_at"].tzinfo is not None and buy["launchpad"] == "pump"
    tin = wi.activity_to_trade("sol", W, activity(2, event="transferIn", src="Sender1"))
    tout = wi.activity_to_trade("sol", W, activity(3, event="transferOut", dst="Receiver1"))
    assert (tin["side"], tin["counterparty"], tout["side"], tout["counterparty"]) == ("transfer_in", "Sender1", "transfer_out", "Receiver1")
    assert wi.activity_to_trade("sol", W, {"event_type": "add", "timestamp": NOW, "token": {"address": "x"}}) is None
    assert wi.activity_to_trade("sol", W, {"event_type": "buy", "token": {"address": "x"}}) is None  # no timestamp
    assert wi.activity_to_trade("sol", W, {"event_type": "buy", "timestamp": NOW, "token": {}}) is None  # no token


async def test_first_sync_walks_the_pages_and_remembers_where_it_stopped(factory):
    rows = [activity(i, ago=100 * i + 100) for i in range(8)]  # 8 trades, newest first, 3 per page
    wallet = await make_wallet(factory)
    client = FakeClient(rows)
    async with factory() as s:
        wallet = await s.get(Wallet, wallet.id)
        result = await wi.sync_activity(s, client, wallet, budget=2)
        assert result == {"requests": 2, "new_trades": 6}
        assert wallet.history_complete is False and wallet.activity_cursor == "6"  # next older page
        assert wallet.history_newest_ts == NOW - 100 and wallet.history_oldest_ts == NOW - 600
        # a later pass: nothing new at the top, so the budget goes to backfilling older history
        client.calls.clear()
        result = await wi.sync_activity(s, client, wallet, budget=3)
        assert result["new_trades"] == 2 and [c for c in client.calls if c[0] == "activity"][-1][1] == "6"
        assert wallet.history_complete is True
        assert await s.scalar(select(func.count()).select_from(WalletTrade)) == 8


async def test_new_trades_at_the_top_are_picked_up_without_duplicates(factory):
    rows = [activity(i, ago=100 * i + 100) for i in range(4)]
    wallet = await make_wallet(factory)
    client = FakeClient(rows)
    async with factory() as s:
        wallet = await s.get(Wallet, wallet.id)
        await wi.sync_activity(s, client, wallet, budget=5)  # whole history (2 pages) -> complete
        assert wallet.history_complete is True
        client.rows = [activity(100 + i, ago=10 + i) for i in range(2)] + rows  # two brand-new trades appear
        result = await wi.sync_activity(s, client, wallet, budget=5)
        assert result["new_trades"] == 2
        again = await wi.sync_activity(s, client, wallet, budget=5)
        assert again["new_trades"] == 0
        assert await s.scalar(select(func.count()).select_from(WalletTrade)) == 6


async def test_profits_stats_and_holdings_are_stored(factory):
    await make_wallet(factory)
    profits = {p: {"realized_profit": "100.5", "realized_profit_cost": "1000", "unrealized_profit": "5",
                   "total_profit": "105.5", "total_cost": "1100", "buy": 10, "sell": 8} for p in wi.PERIODS_PROFITS}
    stats = {"30d": {"realized_profit": "90", "total_cost": "900", "buy": 7, "sell": 6, "last_timestamp": NOW,
                     "pnl_stat": {"winrate": 0.55, "token_num": 20, "avg_holding_period": 5000},
                     "common": {"fund_from": "FunderXYZ", "created_at": NOW - 99999, "name": "Whale1"}}}
    holdings = [{"token": {"address": "Tok1", "symbol": "TK"}, "balance": "200", "usd_value": "50",
                 "history_bought_cost": "30", "history_sold_income": "10", "realized_profit": "4",
                 "unrealized_profit": "20", "total_profit": "24", "history_total_buys": 2, "history_total_sells": 1,
                 "start_holding_at": NOW - 5000, "end_holding_at": 0}]
    client = FakeClient(profits=profits, stats=stats, holdings=holdings)
    async with factory() as s:
        wallet = (await s.scalars(select(Wallet))).first()
        assert await wi.sync_profits(s, client, "sol", [wallet]) == 4  # one request per period
        assert await wi.sync_stats(s, client, wallet) == 2
        assert await wi.sync_holdings(s, client, wallet) == 1
        assert await s.scalar(select(func.count()).select_from(WalletSnapshot)) == 4 + 1  # stats(7d) was empty
        snap = (await s.scalars(select(WalletSnapshot).where(WalletSnapshot.source == "gmgn_stats"))).one()
        assert float(snap.win_rate) == 0.55 and snap.token_count == 20 and snap.avg_holding_seconds == 5000
        assert wallet.funded_by == "FunderXYZ" and wallet.name == "Whale1" and wallet.last_trade_at is not None
        prices = await wi.wallet_prices(s, "sol", W)
        assert prices == {"Tok1": 0.25}
        # a second holdings sync updates the row instead of duplicating it
        await wi.sync_holdings(s, client, wallet)
        assert await s.scalar(select(func.count()).select_from(WalletPosition)) == 1
        info = await wi.provider_snapshots(s, "sol", W)
        assert info["all"]["gmgn_profits"]["roi"] == pytest.approx(0.1005) and info["30d"]["gmgn_stats"]["win_rate"] == 0.55


async def test_performance_is_computed_from_stored_trades_and_stored_once_a_day(factory):
    rows = []
    for i in range(6):  # six tokens: buy then sell at a profit
        rows += [activity(2 * i, "sell", f"T{i}", amount=10, usd=13, ago=1000 + i), activity(2 * i + 1, "buy", f"T{i}", amount=10, usd=10, ago=5000 + i)]
    wallet = await make_wallet(factory)
    async with factory() as s:
        wallet = await s.get(Wallet, wallet.id)
        await wi.sync_activity(s, FakeClient(rows, page=50), wallet, budget=3)
        report = await wi.compute_performance(s, wallet)
        w = report["windows"]["all"]
        assert w["realized_pnl_usd"] == pytest.approx(6 * (13 - 10) - 12 * 0.03, abs=0.01)  # fees (gas+dex) on both legs
        assert w["trades_won"] == 6 and w["reliability"] == "complete" and w["assessment"] == "profitable"
        assert report["coverage"]["history_complete"] is True
        await wi.compute_performance(s, wallet)  # same day again: updated in place
        assert await s.scalar(select(func.count()).select_from(WalletPerformance)) == len(report["windows"])
        stored = (await s.scalars(select(WalletPerformance).where(WalletPerformance.window == "all"))).one()
        assert stored.reliability == "complete" and stored.metrics["trades_won"] == 6


async def test_registry_discovers_wallets_from_smart_money_and_is_idempotent(factory):
    async with factory() as s:
        for i, (chain, wallet) in enumerate([("sol", "SolWallet" + "a" * 30), ("robinhood", "0xAbC" + "1" * 37), ("sol", "SolWallet" + "a" * 30)]):
            s.add(SmartMoneyTrade(
                trade_key=f"k{i}", chain=chain, source="smartmoney", wallet=wallet, side="buy", token_address="Tok",
                traded_at=datetime.now(UTC) - timedelta(minutes=i + 1), wallet_name="Whale" if i == 0 else None))
        await s.commit()
        assert await wi.register_from_smart_money(s) == 2
        assert await wi.register_from_smart_money(s) == 0
        rows = {(w.chain, w.address): w for w in (await s.scalars(select(Wallet))).all()}
        assert ("robinhood", ("0xAbC" + "1" * 37).lower()) in rows  # EVM addresses are stored lower-case
        assert rows[("sol", "SolWallet" + "a" * 30)].name == "Whale"


async def test_chain_resolution_and_tracking(factory):
    async with factory() as s:
        await wi.set_tracked(s, "bsc", "0x" + "ab" * 20)
        assert (await wi.resolve_wallet_chain(s, "0x" + "AB" * 20, None)) == "bsc"
        await wi.set_tracked(s, "base", "0x" + "ab" * 20)
        with pytest.raises(wi.AmbiguousWallet):
            await wi.resolve_wallet_chain(s, "0x" + "ab" * 20, None)
        assert await wi.resolve_wallet_chain(s, "0x" + "ab" * 20, "base") == "base"
        with pytest.raises(LookupError):
            await wi.resolve_wallet_chain(s, "0x" + "cd" * 20, None)
        wallet = await wi.set_tracked(s, "bsc", "0x" + "ab" * 20, tracked=False)
        assert wallet.tracked is False


async def test_run_pass_respects_the_request_budget_and_prefers_tracked_wallets(factory):
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,elysium",
                        wallet_sync_budget=4, wallet_activity_pages=2)
    async with factory() as s:
        for i in range(3):
            s.add(Wallet(chain="sol", address=f"W{i}" + "x" * 30, tracked=(i == 0), source="smartmoney"))
        s.add(Wallet(chain="elysium", address="0x" + "9" * 40, tracked=True, source="tracked"))  # not on GMGN
        await s.commit()
        client = FakeClient([activity(i, ago=100 * i + 100) for i in range(5)], profits={
            p: {"realized_profit": "1", "realized_profit_cost": "10", "total_profit": "1", "total_cost": "10", "buy": 1, "sell": 1}
            for p in wi.PERIODS_PROFITS})
        sync = wi.WalletSync()
        sync.last_registry = time.monotonic()  # skip the registry step
        result = await sync.run_pass(s, settings, client)
        assert result["requests"] <= 4 and len(client.calls) == result["requests"]
        first = client.calls[0]
        assert first[0] == "activity"  # the tracked wallet is served first
        assert not any(c[0] == "profits" and any("0x9999" in w for w in c[2]) for c in client.calls)  # elysium never asked
        tracked = (await s.scalars(select(Wallet).where(Wallet.tracked, Wallet.chain == "sol"))).one()
        assert tracked.last_activity_sync_at is not None


async def test_disabled_sync_does_nothing(factory):
    off = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", wallet_intel_enabled=False)
    async with factory() as s:
        client = FakeClient()
        assert await wi.WalletSync().run_pass(s, off, client) == {"requests": 0, "wallets": 0, "trades": 0}
        assert client.calls == []


async def test_activity_and_profits_take_turns_so_neither_starves(factory):
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol",
                        wallet_sync_budget=4, wallet_activity_pages=4, wallet_top_active=0)
    async with factory() as s:
        for i in range(5):
            s.add(Wallet(chain="sol", address=f"W{i}" + "y" * 30, tracked=True, source="tracked"))
        await s.commit()
        profits = {p: {"realized_profit": "1", "realized_profit_cost": "10", "total_profit": "1", "total_cost": "10", "buy": 1, "sell": 1}
                   for p in wi.PERIODS_PROFITS}
        client = FakeClient([activity(i, ago=100 * i + 100) for i in range(40)], profits=profits)
        sync = wi.WalletSync()
        sync.last_registry = time.monotonic()
        kinds = set()
        for _ in range(2):
            client.calls.clear()
            await sync.run_pass(s, settings, client)
            kinds.add(client.calls[0][0])
        assert kinds == {"activity", "profits"}  # one pass led with activity, the other with provider PnL
