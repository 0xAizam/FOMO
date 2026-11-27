"""Read a fomo.family profile with the logged-in session and print the P&L report.

Uses the user's own Google account (FOMO_SITE_GOOGLE_EMAIL / FOMO_SITE_GOOGLE_PASSWORD
in .env). The first run performs the login; the browser session is saved in
FOMO_SITE_STORAGE_DIR so later runs go straight to the profile pages.

Examples:
    python scripts/fomo_site_profile.py --handle pricedin
    python scripts/fomo_site_profile.py --handle pricedin --handle DegenCapitalLLC --csv report.csv
"""

import argparse
import asyncio
import csv
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import get_settings
from app.providers.fomo_site import FomoSiteProvider, FomoSiteProviderError
from app.utils.logging import configure_logging

LOGGER = logging.getLogger(__name__)


def print_report(summary: dict, open_positions: list[dict], closed_rows: list[dict]) -> None:
    print(f"\n=== @{summary['handle']} ({summary.get('displayName') or ''}) ===")
    print(
        f"followers={summary.get('followers')} trades={summary.get('totalTrades')} "
        f"cash={summary.get('cashUsd')} pages={summary.get('closedScrapedPages')}"
    )
    wins, losses = summary.get("wins", 0), summary.get("losses", 0)
    total = wins + losses
    rate = f"{100 * wins / total:.1f}%" if total else "—"
    print(
        f"closed: {total} (W{wins}/L{losses}, win rate {rate}) | "
        f"realized: {float(summary.get('realizedPnlUsd') or 0):+,.2f} | "
        f"unrealized: {float(summary.get('unrealizedPnlUsd') or 0):+,.2f}"
    )

    if open_positions:
        print(f"\n--- Open positions ({len(open_positions)}) ---")
        for row in open_positions:
            print(
                f"{row['token']:<12} value {row.get('valueUsd') or '—':>15} "
                f"unPnL {row.get('unrealizedPnlUsd') or '—':>15} qty {row.get('quantity') or '—'}"
            )

    if closed_rows:
        print(f"\n--- Closed positions ({len(closed_rows)}) ---")
        for row in closed_rows:
            hold = row.get("holdingSeconds")
            hold_text = f"{int(hold) // 3600}h" if hold not in (None, "") else "—"
            print(
                f"{row['token']:<12} invested {row.get('investedUsd') or '—':>12} "
                f"PnL {row.get('realizedPnlUsd') or '—':>14} {hold_text:>6}"
            )


async def run(handles: list[str], csv_path: str | None, refresh: bool) -> int:
    settings = get_settings()
    provider = FomoSiteProvider(
        base_url=settings.fomo_site_base_url,
        google_email=settings.fomo_site_google_email,
        google_password=settings.fomo_site_google_password,
        storage_dir=settings.fomo_site_storage_dir,
        headless=settings.fomo_site_headless,
        executable_path=settings.browser_executable_path,
        render_timeout_seconds=settings.fomo_site_render_timeout_seconds,
        request_delay_seconds=settings.fomo_site_request_delay_seconds,
        cache_seconds=0 if refresh else settings.fomo_site_cache_seconds,
        max_pages=settings.fomo_site_max_pages,
    )
    csv_rows: list[dict] = []
    token_rows: list[dict] = []
    swap_rows: list[dict] = []
    failures = 0
    try:
        for handle in handles:
            try:
                report = await provider.read_profile(handle, force=refresh)
            except FomoSiteProviderError as exc:
                LOGGER.error("Profile %s failed: %s", handle, exc)
                failures += 1
                continue
            summary = report.summary()
            open_rows = [
                {
                    "token": balance.token_symbol,
                    "quantity": str(balance.amount) if balance.amount is not None else "",
                    "valueUsd": str(balance.value_usd) if balance.value_usd is not None else "",
                    "unrealizedPnlUsd": str(trade.unrealized_pnl_usd) if trade.unrealized_pnl_usd is not None else "",
                }
                for balance, trade in report.open_positions
            ]
            closed = [
                {
                    "token": trade.token_symbol,
                    "investedUsd": str(trade.size_usd) if trade.size_usd is not None else "",
                    "realizedPnlUsd": str(trade.realized_pnl_usd) if trade.realized_pnl_usd is not None else "",
                    "holdingSeconds": trade.holding_duration_seconds,
                }
                for trade in report.closed_trades
            ]
            print_report(summary, open_rows, closed)
            for row in report.csv_rows():
                row["handle"] = handle
                csv_rows.append(row)
            # Per-token rollup + per-swap rows for the full picture.
            for row in report.token_breakdown():
                row["handle"] = handle
                token_rows.append(row)
            for trade in report.swaps:
                swap_rows.append({
                    "handle": handle,
                    "token": trade.token_symbol,
                    "side": trade.side,
                    "amountUsd": str(trade.size_usd) if trade.size_usd is not None else "",
                    "capturedAt": trade.captured_at.isoformat(),
                })
    finally:
        await provider.aclose()

    if csv_path and csv_rows:
        fieldnames = ["handle", "status", "token", "chain", "quantity", "investedUsd",
                      "valueUsd", "realizedPnlUsd", "unrealizedPnlUsd", "holdingSeconds"]
        with open(csv_path, "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(csv_rows)
        print(f"\nCSV written: {csv_path} ({len(csv_rows)} rows)")
    if csv_path and token_rows:
        token_path = csv_path.replace(".csv", "-tokens.csv")
        fieldnames = ["handle", "token", "buys", "sells", "boughtUsd", "soldUsd",
                      "realizedPnlUsd", "unrealizedPnlUsd", "openValueUsd", "is_open", "is_closed", "closedCount"]
        with open(token_path, "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(token_rows)
        print(f"Token rollup CSV: {token_path} ({len(token_rows)} tokens)")
    if csv_path and swap_rows:
        swaps_path = csv_path.replace(".csv", "-swaps.csv")
        with open(swaps_path, "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["handle", "token", "side", "amountUsd", "capturedAt"])
            writer.writeheader()
            writer.writerows(swap_rows)
        print(f"Swaps CSV: {swaps_path} ({len(swap_rows)} swaps)")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Read a fomo.family profile with the logged-in session")
    parser.add_argument("--handle", action="append", required=True, help="profile handle (repeatable)")
    parser.add_argument("--csv", dest="csv_path", default=None, help="write all positions to this CSV file")
    parser.add_argument("--refresh", action="store_true", help="ignore the cache and read every page again")
    args = parser.parse_args()
    configure_logging()
    try:
        return asyncio.run(run(args.handle, args.csv_path, args.refresh))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
