"""Continuous collection worker. It performs no trading or transaction signing."""

import asyncio
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.collectors.leaderboard import LeaderboardCollector  # noqa: E402
from app.config.settings import get_settings  # noqa: E402
from app.database.migrate import ensure_schema  # noqa: E402
from app.database.session import SessionLocal, engine  # noqa: E402
from app.monitoring.deduplication import RedisDeduplicator  # noqa: E402
from app.providers.factory import create_provider  # noqa: E402
from app.providers.gmgn import GmgnClient  # noqa: E402
from app.providers.public_markets import PublicMarkets  # noqa: E402
from app.services import early_entries  # noqa: E402
from app.services.alert_service import AlertService  # noqa: E402
from app.services.discovery import refresh_discovery  # noqa: E402
from app.services.emerging_service import find_emerging_traders  # noqa: E402
from app.services.fomo_site_service import FomoSiteService  # noqa: E402
from app.services.gmgn_service import enrich_wallets  # noqa: E402
from app.services.ingestion_service import IngestionService  # noqa: E402
from app.services.onchain_service import scan_wallets  # noqa: E402
from app.services.smart_money import refresh_smart_money  # noqa: E402
from app.services.wallet_intel import WalletSync, compute_performance  # noqa: E402
from app.services.watch_signals import SignalScanner  # noqa: E402
from app.services.watchlist_service import refresh_watchlist  # noqa: E402
from app.telegram.bot import TelegramHub  # noqa: E402
from app.telegram.platform import BotManager  # noqa: E402
from app.utils.logging import configure_logging  # noqa: E402

LOGGER = logging.getLogger("worker")
_LOCK_HANDLE = None


def acquire_single_instance() -> bool:
    """Only one worker may run: two would double every alert and GMGN call."""
    global _LOCK_HANDLE
    lock_dir = Path(__file__).resolve().parents[1] / ".runtime"
    lock_dir.mkdir(exist_ok=True)
    handle = open(lock_dir / "worker.lock", "a+")  # noqa: SIM115 - held for the process lifetime
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _LOCK_HANDLE = handle
    return True


async def picks_loop(settings, hub, client) -> None:
    """Radar picks on their own clock: check open picks every minute, look for new ones every three, whatever the main loop is doing."""
    last_new = 0.0
    while True:
        try:
            from app.services import picks as _picks

            async with SessionLocal() as session:
                if client is not None:
                    try:  # a failed evaluation (e.g. a locked database) must not also skip the search for new picks
                        done = await _picks.evaluate_open(session, client, settings, 14, notifier=hub)
                        if done["closed"]:
                            LOGGER.info("Radar picks: %s closed and learned from", done["closed"])
                        exits = await _picks.check_smart_exits(session, notifier=hub)
                        if exits:
                            LOGGER.info("Radar picks: smart money is selling %s open pick(s)", exits)
                    except Exception:
                        await session.rollback()
                        LOGGER.exception("picks evaluation failed; retrying next minute")
                if time.monotonic() - last_new >= 180:
                    made = await _picks.generate(session, settings, client=client, notifier=hub)
                    last_new = time.monotonic()
                    if made["created"]:
                        LOGGER.info("Radar picks: %s new (considered %s, blocked %s)", made["created"], made["considered"], made["blocked"])
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("picks loop failed; retrying")
        await asyncio.sleep(60)


async def catalog_loop(settings) -> None:
    """Full token list of the chains GMGN does not cover (Elysium), every 10 minutes."""
    from app.providers.public_markets import PublicMarkets
    from app.services import chain_catalog as _catalog

    if not _catalog.catalog_chains(settings):
        return
    from app.providers.elysium import ElysiumClient
    from app.services import elysium as _ely

    public = PublicMarkets()
    ely_client = ElysiumClient(settings.elyscan_api_key)
    last_onchain = 0.0
    try:
        while True:
            try:
                async with SessionLocal() as session:
                    counts = await _catalog.refresh(session, public, settings)
                    LOGGER.info("Chain catalog: %s", ", ".join(f"{c} {n} tokens" for c, n in counts.items()))
                    if "elysium" in counts:
                        rows = await _ely.catalog_rows(session)
                        tr = await _ely.refresh_trades(session, public, rows)
                        LOGGER.info("Elysium trades: %s pools read, %s new trades, %s failed", tr["pools"], tr["new"], tr["failed"])
                        if settings.elyscan_api_key and time.monotonic() - last_onchain >= 1800:
                            oc = await _ely.refresh_onchain(session, ely_client, rows)
                            LOGGER.info("Elysium on-chain: %s token summaries, %s failed, rpc ok=%s", oc["tokens"], oc["failed"], oc["rpc_ok"])
                            last_onchain = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("chain catalog refresh failed; retrying")
            await asyncio.sleep(600)
    finally:
        await public.aclose()
        await ely_client.aclose()


async def hype_loop(client) -> None:
    """Promotion, searches and followed X posts, every 10 minutes (public endpoints only, no key)."""
    import httpx

    from app.services import hype as _hype

    while True:
        try:
            async with httpx.AsyncClient(timeout=20) as http, SessionLocal() as session:
                res = await _hype.refresh(session, http, client)
                LOGGER.info("Hype: %s promoted tokens, %s searched, %s X posts sampled (dexscreener=%s)", res["tokens"], res["ranked"], res["posts_sampled"], res["dexscreener"])
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("hype refresh failed; retrying")
        await asyncio.sleep(600)


CYCLE_LIMIT = 2400  # seconds (a cycle takes 15-20 minutes on the 1-CPU server; the limit only has to catch an await that never returns)


async def run() -> None:
    settings = get_settings()
    legacy = settings.fomo_pipeline_enabled
    provider = create_provider(settings) if legacy else None
    public = PublicMarkets() if settings.public_feeds_enabled else None
    hub = TelegramHub(settings, SessionLocal)
    await hub.load_chats() if hub.enabled else None
    alert_service = AlertService(
        deduplicator=RedisDeduplicator(settings.redis_url, settings.alert_cooldown_seconds),
        notifier=hub,
    )
    bot_task = asyncio.create_task(hub.run_polling()) if hub.enabled else None
    bot_manager = BotManager(settings, SessionLocal)
    manager_task = asyncio.create_task(bot_manager.run_loop())
    gmgn_client = GmgnClient(
        command=settings.gmgn_cli_command,
        request_timeout_seconds=settings.gmgn_request_timeout_seconds,
        # background polling is slower than interactive lookups, so searches never wait in line
        min_spacing_seconds=settings.gmgn_background_spacing_seconds,
    ) if settings.gmgn_enabled else None
    fomo_site = FomoSiteService(settings) if settings.fomo_site_enabled else None
    picks_task = asyncio.create_task(picks_loop(settings, hub, gmgn_client)) if settings.signals_enabled else None
    hype_task = asyncio.create_task(hype_loop(gmgn_client))
    catalog_task = asyncio.create_task(catalog_loop(settings))
    await ensure_schema()  # Alembic migrations, never create_all
    last_onchain_scan = 0.0
    last_gmgn_enrich = 0.0
    last_smart_money = 0.0
    last_discovery = 0.0
    last_watchlist = 0.0
    last_signals = 0.0
    last_wallets = 0.0
    last_performance = 0.0
    last_clusters = 0.0
    last_signal_scan = 0.0
    last_lifecycle = 0.0
    last_health = 0.0
    last_traders = 0.0
    last_snapshots = 0.0
    last_beat = 0.0
    loop_started = time.monotonic()
    from app.services import provider_health as _provider_health

    _provider_health.ROLE["name"] = "worker"
    last_signal_eval = 0.0
    scanner = SignalScanner()
    wallet_sync = WalletSync()
    last_fomo_site = 0.0
    try:
        async def cycle() -> None:
            nonlocal last_onchain_scan, last_gmgn_enrich, last_smart_money, last_discovery, last_watchlist, last_signals, last_wallets, last_performance, last_clusters, last_signal_scan, last_lifecycle, last_health, last_traders, last_snapshots, last_beat, loop_started, last_signal_eval, last_fomo_site
            # Every stage runs inside its own try/except: a hung or failing
            # GMGN call (or the provider) must never kill the loop — a dead
            # loop silently froze alerts and all market feeds for hours.
            async with SessionLocal() as session:
                if legacy:
                    try:
                        await IngestionService(
                            LeaderboardCollector(provider), provider,
                            detail_limit=settings.detail_collection_limit,
                            concurrency=settings.max_concurrent_provider_requests,
                            alert_service=alert_service,
                            alert_threshold=settings.watchlist_score_threshold,
                            confidence_threshold=settings.watchlist_confidence_threshold,
                        ).collect_leaderboard(session)
                        await session.commit()
                    except Exception:
                        await session.rollback()  # a failed flush must not poison the stages after it
                        LOGGER.exception("leaderboard collection failed; retrying next cycle")
                # GMGN stages run BEFORE the slow on-chain scan: the scan walks
                # 50 wallets across 3 chains and can take 15+ minutes with
                # provider fallbacks; if it ran first it would starve the
                # market feeds that generate the Alerts tab.
                if gmgn_client is not None:
                    if time.monotonic() - last_smart_money >= settings.smart_money_interval_seconds:
                        try:
                            sm = await refresh_smart_money(session, settings, gmgn_client, alert_service)
                            LOGGER.info(
                                "Smart money: %s rows fetched, %s new trades, %s tokens, %s alerts, %s errors",
                                sm["fetched"], sm["new_trades"], sm["tokens"], sm["alerts"], sm["errors"],
                            )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("smart-money refresh failed; skipping this window")
                        last_smart_money = time.monotonic()
                        await session.commit()
                if time.monotonic() - last_discovery >= settings.gmgn_market_interval_seconds:
                    try:
                        found = await refresh_discovery(
                            session, settings, gmgn_client, public, alert_service
                        )
                        LOGGER.info(
                            "Discovery: %s candidates, %s ranked, %s alerts, %s stocks / %s unsafe / %s unverified hidden",
                            found["candidates"], found["ranked"], found["alerts"], found["stocks_hidden"],
                            found["unsafe_hidden"], found["unverified_hidden"],
                        )
                    except Exception:
                        await session.rollback()  # a failed flush must not poison the stages after it
                        LOGGER.exception("discovery refresh failed; skipping this window")
                    last_discovery = time.monotonic()
                    await session.commit()
                if gmgn_client is not None and legacy:
                    if time.monotonic() - last_gmgn_enrich >= settings.gmgn_enrich_interval_seconds:
                        try:
                            summary = await enrich_wallets(session, settings, gmgn_client)
                            LOGGER.info(
                                "GMGN wallet enrichment: %s wallets, %s trades, %s balances, %s errors",
                                summary["wallets"], summary["saved_trades"],
                                summary["saved_balances"], summary["errors"],
                            )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("GMGN enrichment failed; skipping this window")
                        last_gmgn_enrich = time.monotonic()
                if gmgn_client is not None:
                    if time.monotonic() - last_watchlist >= settings.watchlist_interval_seconds:
                        try:
                            watched = await refresh_watchlist(session, settings, gmgn_client, alert_service)
                            LOGGER.info(
                                "Watchlist refresh: %s/%s tokens, %s moving, %s errors",
                                watched["refreshed"], watched["items"],
                                watched["moved"], watched["errors"],
                            )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("watchlist refresh failed; skipping this window")
                        last_watchlist = time.monotonic()
                    if time.monotonic() - last_signals >= 20:
                        try:
                            sig = await scanner.scan(session, settings, gmgn_client, alert_service)
                            if sig["checked"] or sig["signals"]:
                                LOGGER.info(
                                    "Watch signals: %s candle checks, %s signals, %s errors",
                                    sig["checked"], sig["signals"], sig["errors"],
                                )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("watch-signal scan failed; skipping this window")
                        last_signals = time.monotonic()
                    if settings.wallet_intel_enabled and time.monotonic() - last_wallets >= 20:
                        try:
                            wres = await wallet_sync.run_pass(session, settings, gmgn_client)
                            eres = await early_entries.run_pass(session, settings, gmgn_client)
                            if wres["requests"] or eres["requests"] or eres["created"]:
                                LOGGER.info(
                                    "Wallet intel: %s requests, %s wallets, %s new trades | early entries: %s new, %s updated",
                                    wres["requests"], wres["wallets"], wres["trades"], eres["created"], eres["updated"],
                                )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("wallet intelligence pass failed; skipping this window")
                        last_wallets = time.monotonic()
                    if settings.wallet_intel_enabled and time.monotonic() - last_traders >= 1800:
                        try:
                            from app.services import trader_db as _trader_db

                            tres = await _trader_db.run_pass(session)
                            if tres["profiles"]:
                                LOGGER.info("Good-trader database: %s profiles refreshed, %s qualify", tres["profiles"], tres["qualifying"])
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("trader database pass failed; skipping this window")
                        last_traders = time.monotonic()
                    if time.monotonic() - last_snapshots >= 300:
                        try:
                            from app.services import token_history as _token_history

                            snap = await _token_history.record_from_hot_list(session)
                            if snap["added"]:
                                LOGGER.info("Token history: %s snapshots recorded, %s old ones pruned", snap["added"], snap["pruned"])
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("token history recording failed; skipping this window")
                        last_snapshots = time.monotonic()
                    if time.monotonic() - last_health >= 15:
                        try:
                            await _provider_health.publish(session)
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.debug("provider health publish failed", exc_info=True)
                        last_health = time.monotonic()
                    if time.monotonic() - last_lifecycle >= 600:
                        try:
                            from app.services import token_intel as _token_intel

                            rec = await _token_intel.record_lifecycle(session)
                            if rec["recorded"]:
                                LOGGER.info("Token lifecycle: %s stage changes recorded (%s tokens checked)", rec["recorded"], rec["checked"])
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("lifecycle recording failed; skipping this window")
                        last_lifecycle = time.monotonic()
                    if settings.signals_enabled and time.monotonic() - last_signal_scan >= 60:
                        try:
                            from app.services import signals as _signals

                            scan_started = time.monotonic()
                            found = await _signals.scan(session, settings, client=gmgn_client)
                            LOGGER.info("Signal scan: %s candidate tokens, %s inspected live, %s new signals, %.0f s",
                                        found["candidates"], found.get("inspected", 0), found["created"], time.monotonic() - scan_started)
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("signal scan failed; skipping this window")
                        last_signal_scan = time.monotonic()
                    if settings.signals_enabled and time.monotonic() - last_signal_eval >= 30:
                        try:
                            from app.services import signals as _signals

                            await _signals.evaluate_pending(session, gmgn_client, settings, settings.signal_eval_budget)
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("signal evaluation failed; skipping this window")
                        last_signal_eval = time.monotonic()
                    if settings.wallet_intel_enabled and time.monotonic() - last_clusters >= 7200:
                        try:
                            from app.services import intelligence as _intel

                            cres = await _intel.refresh_clusters(session)
                            LOGGER.info("Wallet clusters: %s clusters, %s wallets", cres["clusters"], cres["wallets_in_clusters"])
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("cluster refresh failed; skipping this window")
                        last_clusters = time.monotonic()
                    if settings.wallet_intel_enabled and time.monotonic() - last_performance >= 1800:
                        try:
                            from sqlalchemy import select as _select

                            from app.database.models import Wallet as _Wallet

                            tracked = (await session.scalars(_select(_Wallet).where(_Wallet.tracked.is_(True)))).all()
                            for tracked_wallet in tracked:
                                await compute_performance(session, tracked_wallet)  # one stored row per window per day
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("wallet performance snapshot failed; skipping this window")
                        last_performance = time.monotonic()
                    # Commit immediately: alerts and trades must reach the API
                    # without waiting for the multi-minute on-chain scan that
                    # follows in the same loop iteration.
                    await session.commit()
                if legacy and settings.chain_scan_enabled and time.monotonic() - last_onchain_scan >= settings.chain_scan_interval_seconds:
                    try:
                        await scan_wallets(session, settings)
                    except Exception:
                        await session.rollback()  # a failed flush must not poison the stages after it
                        LOGGER.exception("on-chain scan failed; skipping this window")
                    last_onchain_scan = time.monotonic()
                    await session.commit()
                if legacy:
                    try:
                        emerging = await find_emerging_traders(session, settings, 50)
                        for item in emerging:
                            await alert_service.create_alert(
                                session, item["trader"]["id"], "EMERGING_WHALE", item,
                                f"{item['history_points']}:{item['score_change']}:{item['emerging_status']}",
                            )
                    except Exception:
                        await session.rollback()  # a failed flush must not poison the stages after it
                        LOGGER.exception("emerging-trader scan failed; skipping this window")
                if fomo_site is not None and fomo_site.watch_handles():
                    if time.monotonic() - last_fomo_site >= settings.fomo_site_watch_interval_seconds:
                        try:
                            refreshed = await fomo_site.refresh_watchlist(session)
                            LOGGER.info(
                                "fomo-site watch refresh: %s profiles, %s failures",
                                sum(1 for item in refreshed if "error" not in item),
                                sum(1 for item in refreshed if "error" in item),
                            )
                        except Exception:
                            await session.rollback()  # a failed flush must not poison the stages after it
                            LOGGER.exception("fomo-site watch refresh failed; skipping this window")
                        last_fomo_site = time.monotonic()
                        await session.commit()
                if provider is not None and provider.capabilities().get("alerts"):
                    try:
                        for event in await provider.get_alerts(50):
                            await alert_service.create_provider_alert(session, event)
                    except Exception:
                        await session.rollback()  # a failed flush must not poison the stages after it
                        LOGGER.exception("provider alert pull failed; skipping this window")
                await session.commit()
            if time.monotonic() - last_beat >= 20:
                try:
                    from app.services import monitoring as _monitoring

                    async with SessionLocal() as beat_session:
                        await _monitoring.beat(beat_session, round(time.monotonic() - loop_started, 1))
                except Exception:
                    LOGGER.debug("heartbeat failed", exc_info=True)
                last_beat = time.monotonic()
            loop_started = time.monotonic()

        while True:
            # Watchdog: one cycle normally takes 5-20 minutes. If it is still running after CYCLE_LIMIT seconds, some await never returned
            # (a connection that died with the network). Say where it is stuck, cancel it and start the next cycle instead of freezing
            # every market feed (the hot-token list, and with it the picks, went stale for 1.5 hours once).
            cycle_task = asyncio.ensure_future(cycle())
            done, _ = await asyncio.wait({cycle_task}, timeout=CYCLE_LIMIT)
            if done:
                try:
                    cycle_task.result()
                except Exception:
                    LOGGER.exception("worker cycle failed; starting the next one")  # a crash here used to end the whole worker
            else:
                import io

                where = io.StringIO()
                cycle_task.print_stack(limit=6, file=where)
                LOGGER.error("worker cycle stuck for more than %s s; cancelling it. Waiting at:\n%s", CYCLE_LIMIT, where.getvalue())
                cycle_task.cancel()
                await asyncio.gather(cycle_task, return_exceptions=True)
                loop_started = time.monotonic()
            await asyncio.sleep(min(settings.leaderboard_interval_seconds, 10))
    finally:
        if picks_task is not None:
            picks_task.cancel()
            await asyncio.gather(picks_task, return_exceptions=True)
        hype_task.cancel()
        await asyncio.gather(hype_task, return_exceptions=True)
        catalog_task.cancel()
        await asyncio.gather(catalog_task, return_exceptions=True)
        manager_task.cancel()
        await asyncio.gather(manager_task, return_exceptions=True)
        if bot_task is not None:
            bot_task.cancel()
            await asyncio.gather(bot_task, return_exceptions=True)
        await hub.aclose()
        close = getattr(provider, "aclose", None)
        if close:
            await close()
        if public is not None:
            await public.aclose()
        if gmgn_client is not None:
            await gmgn_client.aclose()
        if fomo_site is not None:
            await fomo_site.aclose()
        await engine.dispose()


if __name__ == "__main__":
    configure_logging(get_settings().log_level)
    if not acquire_single_instance():
        LOGGER.info("Another worker is already running; exiting.")
        raise SystemExit(0)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
