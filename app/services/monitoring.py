"""Production monitoring: is the worker alive, is data fresh, is work piling up, are alerts failing, how big is the database?

The worker writes a heartbeat every loop (``worker_heartbeat``); everything else is read from the database. ``collect`` returns a plain dict
(also rendered as Prometheus text) with an overall ``status`` and the list of reasons when it is not ``ok``.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import get_settings
from app.database.migrate import head_revision
from app.database.models import (
    AlertDelivery,
    Bot,
    EarlyEntry,
    Signal,
    SmartMoneyTrade,
    TokenSnapshot,
    TraderProfile,
    Wallet,
    WalletTrade,
)
from app.services import provider_health
from app.services.smart_money import load_snapshot, save_snapshot

HEARTBEAT_KEY = "worker_heartbeat"
WORKER_STALE_SECONDS = 180
FEED_STALE_SECONDS = 900
BACKUP_STALE_DAYS = 3


async def beat(session: AsyncSession, loop_seconds: float | None = None) -> None:
    await save_snapshot(session, HEARTBEAT_KEY, {"at": datetime.now(UTC).isoformat(), "loop_seconds": loop_seconds})
    await session.commit()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _count(session: AsyncSession, model, *where) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def _db_size(session: AsyncSession) -> int | None:
    url = get_settings().database_url
    if url.startswith("sqlite"):
        path = Path(url.split("///", 1)[-1])
        return path.stat().st_size if path.exists() else None
    try:
        return int((await session.execute(text("select pg_database_size(current_database())"))).scalar() or 0)
    except Exception:
        return None


def _newest_backup_age_days() -> float | None:
    folder = Path("backups")
    files = [f for f in folder.glob("*.db")] if folder.exists() else []
    return round((time.time() - max(f.stat().st_mtime for f in files)) / 86400, 2) if files else None


async def collect(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    reasons: list[str] = []
    beat_row, _ = await load_snapshot(session, HEARTBEAT_KEY)
    worker: dict[str, Any] = {"alive": False, "heartbeat_age_seconds": None, "loop_seconds": None}
    if isinstance(beat_row, dict) and beat_row.get("at"):
        age = (now - _aware(datetime.fromisoformat(beat_row["at"]))).total_seconds()
        worker = {"alive": age <= WORKER_STALE_SECONDS, "heartbeat_age_seconds": int(age), "loop_seconds": beat_row.get("loop_seconds")}
    if not worker["alive"]:
        reasons.append("the worker has not reported in the last 3 minutes (or never): data is not being collected")

    feeds = {}
    for key in ("hot_tokens", "smart_money_tokens"):
        _, at = await load_snapshot(session, key)
        feeds[key] = None if at is None else int((now - _aware(at)).total_seconds())
        if at is None or feeds[key] > FEED_STALE_SECONDS:
            reasons.append(f"feed '{key}' is stale or missing")
    last_trade = await session.scalar(select(func.max(SmartMoneyTrade.traded_at)))
    last_snapshot = await session.scalar(select(func.max(TokenSnapshot.at)))

    queues = {
        "signals_pending": await _count(session, Signal, Signal.status.in_(("pending", "partial"))),
        "early_entries_pending": await _count(session, EarlyEntry, EarlyEntry.status.in_(("pending", "partial"))),
        "alerts_retrying": await _count(session, AlertDelivery, AlertDelivery.status == "failed"),
        "alerts_gave_up_24h": await _count(session, AlertDelivery, AlertDelivery.status == "dead", AlertDelivery.sent_at >= now - timedelta(hours=24)),
    }
    if queues["alerts_gave_up_24h"]:
        reasons.append(f"{queues['alerts_gave_up_24h']} alert deliveries gave up in the last 24h (see the bot delivery history)")
    if queues["alerts_retrying"] > 50:
        reasons.append("many alert deliveries are waiting for a retry")

    providers = await provider_health.combined(session)
    for p in providers:
        if p["status"] in ("down", "degraded"):
            reasons.append(f"provider {p['provider']} is {p['status']}")

    current = None
    try:
        current = (await session.execute(text("select version_num from alembic_version"))).scalar()
    except Exception:
        pass
    head = head_revision()
    if current != head:
        reasons.append("the database schema is not at the latest migration")
    backup_age = _newest_backup_age_days()
    size = await _db_size(session)

    data = {
        "status": "ok" if not reasons else "degraded", "reasons": reasons, "as_of": now, "worker": worker, "feeds_age_seconds": feeds,
        "last_smart_money_trade_age_seconds": None if last_trade is None else int((now - _aware(last_trade)).total_seconds()),
        "last_token_snapshot_age_seconds": None if last_snapshot is None else int((now - _aware(last_snapshot)).total_seconds()),
        "queues": queues, "providers": providers, "schema": {"current": current, "head": head, "up_to_date": current == head},
        "database": {"size_bytes": size, "rows": {
            "smart_money_trades": await _count(session, SmartMoneyTrade), "wallet_trades": await _count(session, WalletTrade),
            "wallets": await _count(session, Wallet), "token_snapshots": await _count(session, TokenSnapshot),
            "signals": await _count(session, Signal), "trader_profiles": await _count(session, TraderProfile), "bots": await _count(session, Bot)}},
        "backup_newest_age_days": backup_age,
    }
    if backup_age is not None and backup_age > BACKUP_STALE_DAYS and get_settings().database_url.startswith("sqlite"):
        data["reasons"].append(f"the newest SQLite backup is {backup_age:.0f} days old (backups are made before migrations; copy the file regularly)")
        data["status"] = "degraded"
    return data


def prometheus(data: dict[str, Any]) -> str:
    """Prometheus text format (https://prometheus.io/docs/instrumenting/exposition_formats/)."""
    lines: list[str] = []

    def gauge(name: str, value, help_: str, labels: dict[str, str] | None = None) -> None:
        if value is None:
            return
        if not any(line.startswith(f"# HELP {name} ") for line in lines):
            lines.extend([f"# HELP {name} {help_}", f"# TYPE {name} gauge"])
        label = "" if not labels else "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}"
        lines.append(f"{name}{label} {float(value):g}")

    gauge("fomo_up", 1 if data["status"] == "ok" else 0, "1 when every monitored check passes")
    gauge("fomo_worker_alive", 1 if data["worker"]["alive"] else 0, "1 when the worker heartbeat is recent")
    gauge("fomo_worker_heartbeat_age_seconds", data["worker"]["heartbeat_age_seconds"], "seconds since the worker last reported")
    for key, age in data["feeds_age_seconds"].items():
        gauge("fomo_feed_age_seconds", age, "age of a stored feed", {"feed": key})
    gauge("fomo_last_smart_money_trade_age_seconds", data["last_smart_money_trade_age_seconds"], "age of the newest stored smart-money trade")
    for key, value in data["queues"].items():
        gauge(f"fomo_{key}", value, "pending work / failing alert deliveries")
    for p in data["providers"]:
        labels = {"provider": p["provider"]}
        gauge("fomo_provider_up", 1 if p["status"] in ("healthy", "idle") else 0, "1 when the provider is healthy or idle", labels)
        gauge("fomo_provider_requests_total", p["requests"], "requests made since the process started", labels)
        gauge("fomo_provider_failures_total", p["failures"], "failed requests since the process started", labels)
        gauge("fomo_provider_latency_ms", p["avg_latency_ms"], "average latency of recent successful requests", labels)
    gauge("fomo_schema_up_to_date", 1 if data["schema"]["up_to_date"] else 0, "1 when the database is at the latest migration")
    gauge("fomo_database_size_bytes", data["database"]["size_bytes"], "database size")
    for table, rows in data["database"]["rows"].items():
        gauge("fomo_table_rows", rows, "rows in a main table", {"table": table})
    gauge("fomo_backup_newest_age_days", data["backup_newest_age_days"], "age of the newest SQLite backup")
    return "\n".join(lines) + "\n"
