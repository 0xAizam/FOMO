"""Schema management: Alembic migrations are the ONLY way the schema changes.

``ensure_schema`` replaces the old ``Base.metadata.create_all`` startup calls. It is safe to call
from several processes at once (API, worker, scripts): a file lock serialises them and the ones
that arrive later find the database already at the head revision.

Before a migration touches a SQLite database that already holds data, a consistent copy is written
to ``backups/`` (the three newest copies are kept), so an upgrade can always be rolled back by hand.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, pool, text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.config.settings import get_settings

LOGGER = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
KEEP_BACKUPS = 3
LOCK_TIMEOUT_SECONDS = 120


def alembic_config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.attributes["database_url"] = database_url
    return config


def head_revision() -> str | None:
    return ScriptDirectory.from_config(alembic_config("sqlite://")).get_current_head()


async def _current_revision(url: str) -> str | None:
    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(lambda sync: MigrationContext.configure(sync).get_current_revision())
    finally:
        await engine.dispose()


async def _has_tables(url: str) -> bool:
    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
            return bool(set(names) - {"alembic_version"})
    finally:
        await engine.dispose()


def sqlite_path(url: str) -> Path | None:
    """File path of a sqlite URL, or None for memory / non-sqlite databases."""
    if not url.startswith("sqlite"):
        return None
    path = url.split("///", 1)[-1]
    if not path or path.startswith(":memory:") or path.startswith("file::memory:"):
        return None
    return Path(path)


def backup_sqlite(path: Path, label: str) -> Path | None:
    """Consistent copy of a live SQLite file (works with WAL and while other processes read)."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    folder = path.resolve().parent / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"{path.stem}-before-{label}-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}"
    source = sqlite3.connect(str(path))
    try:
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    # The copy just written is always kept; of the older ones only the newest survive.
    older = sorted(
        (p for p in folder.glob(f"{path.stem}-before-*{path.suffix}") if p != target),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    for stale in older[KEEP_BACKUPS - 1:]:
        stale.unlink(missing_ok=True)
    return target


class _FileLock:
    """Cross-process lock (works on Windows and POSIX)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(exist_ok=True)
        self.handle = open(path, "a+")  # noqa: SIM115 - held until release()

    def acquire(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError("another process is migrating the database for too long") from None
                time.sleep(0.2)

    def release(self) -> None:
        try:
            if sys.platform == "win32":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.handle.close()


def _upgrade_sync(url: str, backup: bool, lock_dir: Path) -> dict[str, Any]:
    lock = _FileLock(lock_dir / "migrate.lock")
    lock.acquire(LOCK_TIMEOUT_SECONDS)
    try:
        head = head_revision()
        current = asyncio.run(_current_revision(url))
        if current == head:
            return {"changed": False, "from": current, "to": head, "backup": None}
        backup_file = None
        path = sqlite_path(url)
        if backup and path is not None and asyncio.run(_has_tables(url)):
            backup_file = backup_sqlite(path, current or "legacy")
            LOGGER.info("database backup before migration: %s", backup_file)
        LOGGER.info("migrating database %s -> %s", current, head)
        command.upgrade(alembic_config(url), "head")
        return {"changed": True, "from": current, "to": head, "backup": str(backup_file) if backup_file else None}
    finally:
        lock.release()


async def ensure_schema(database_url: str | None = None, backup: bool = True) -> dict[str, Any]:
    """Bring the database to the head revision. Never drops data; raises if a migration fails."""
    settings = get_settings()
    url = database_url or settings.database_url
    if not settings.auto_migrate and database_url is None:
        return {"changed": False, "skipped": True}
    backup = backup and settings.migration_backup
    if sqlite_path(url) is None and url.startswith("sqlite"):
        raise ValueError("in-memory SQLite cannot be migrated; use a file database")
    return await asyncio.to_thread(_upgrade_sync, url, backup, ROOT / ".runtime")


async def schema_status(database_url: str | None = None) -> dict[str, Any]:
    """Current vs head revision (for /health and the admin views)."""
    url = database_url or get_settings().database_url
    head = head_revision()
    try:
        async with asyncio.timeout(10):
            current = await _current_revision(url)
    except Exception as exc:  # reporting must never crash a health check
        return {"current": None, "head": head, "up_to_date": False, "error": type(exc).__name__}
    return {"current": current, "head": head, "up_to_date": current == head}


async def table_names(database_url: str | None = None) -> set[str]:
    url = database_url or get_settings().database_url
    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(text("select 1"))
            rows.close()
            return await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
    finally:
        await engine.dispose()


__all__ = ["alembic_config", "backup_sqlite", "ensure_schema", "head_revision", "schema_status", "sqlite_path", "table_names"]
