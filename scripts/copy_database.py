"""Copy the whole database into another one, e.g. SQLite -> PostgreSQL.

    python scripts/copy_database.py sqlite+aiosqlite:///fomo.db postgresql+asyncpg://user:pass@host:5432/fomo

The destination must be empty. Stop the app and the worker first so nothing changes during the copy.
The URLs are taken from the command line or from SOURCE_DATABASE_URL / TARGET_DATABASE_URL (preferred, so
passwords do not end up in your shell history).
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database.copy import CopyError, copy_database  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    source = args[0] if len(args) > 0 else os.environ.get("SOURCE_DATABASE_URL", "")
    target = args[1] if len(args) > 1 else os.environ.get("TARGET_DATABASE_URL", "")
    if not source or not target:
        print(__doc__)
        return 2
    try:
        counts = asyncio.run(copy_database(source, target))
    except CopyError as exc:
        print(f"copy refused: {exc}")
        return 1
    for table, rows in counts.items():
        print(f"{table}: {rows} rows")
    print("done - row counts verified. Now set DATABASE_URL to the new database.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
