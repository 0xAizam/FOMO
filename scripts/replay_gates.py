"""Replay today's pick gates on every judged pick: what they would have refused and how those picks ended.

    python scripts/replay_gates.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database.session import SessionLocal  # noqa: E402
from app.services import picks  # noqa: E402


async def main() -> None:
    async with SessionLocal() as session:
        out = await picks.replay_gates(session)
    for name in ("all", "kept", "refused"):
        s = out[name]
        rate = "-" if s["win_rate"] is None else f"{s['win_rate']:.0%}"
        avg = "-" if s["avg_return"] is None else f"{s['avg_return']:+.1%}"
        print(f"{name:8} {s['picks']:3} picks  wins {s['wins']:3}  win rate {rate:>5}  avg return {avg}")
    for p in out["refused_picks"]:
        print(f"  refused #{p['id']} {p['symbol']} ({p['result']}): {'; '.join(p['reasons'])}")


if __name__ == "__main__":
    asyncio.run(main())
