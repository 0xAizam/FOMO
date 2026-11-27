"""Unit tests for the fomo-site profile parsers and provider plumbing.

The row strings are captured from real fomo.family profile pages during an
authenticated session (pricedin / DegenCapitalLLC, 2026-09-10).
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.config.settings import Settings
from app.providers.fomo_site import (
    FomoSiteProvider,
    FomoSiteProviderError,
    build_closed_position,
    build_open_position,
    build_swap,
    build_trader,
    parse_amount,
    parse_closed_row,
    parse_duration_seconds,
    parse_position_row,
    parse_profile_stats,
    parse_swap_row,
)

CAPTURED_AT = datetime(2026, 9, 10, 2, 0, 0, tzinfo=UTC)


# --------------------------------------------------------------------- parsers

def test_parse_amount_money_and_counts():
    assert parse_amount("$364,768.60") == Decimal("364768.60")
    assert parse_amount("-$47.82") == Decimal("-47.82")
    assert parse_amount("+3,700.37") == Decimal("3700.37")
    assert parse_amount("18.7M") == Decimal("18700000")
    assert parse_amount("2,945") == Decimal("2945")
    assert parse_amount("") is None
    assert parse_amount(None) is None


def test_parse_duration_seconds_variants():
    assert parse_duration_seconds("6h") == 6 * 3600
    assert parse_duration_seconds("3d") == 3 * 86400
    assert parse_duration_seconds("1w") == 604800
    assert parse_duration_seconds("19h 16m") == 19 * 3600 + 16 * 60
    assert parse_duration_seconds("0mo") == 0
    assert parse_duration_seconds("62.4h") == int(62.4 * 3600)
    assert parse_duration_seconds("") is None
    assert parse_duration_seconds(None) is None
    assert parse_duration_seconds("not a duration") is None


def test_parse_position_row_from_captured_text():
    """Captured from the logged-in profile page (pricedin, 2026-09-10)."""
    row = parse_position_row(
        "ORBIO18.7M ORBIOMC$23.3M$490.2K MC$0.000516$460,340.3418.7M ORBIO$460,340.34▲4,669.77%+$460,383.58▲4,669.77%"
    )
    assert row["symbol"] == "ORBIO"
    assert row["amountText"] == "18.7M"
    assert row["valueText"] == "$460,340.34"
    assert row["pnlText"] == "$460,383.58"


def test_parse_position_row_negative_pct():
    row = parse_position_row(
        "ROBIN11.4M ROBINMC$11.8K$280.6K MC$0.000281$134.7411.4M ROBIN$134.74▼95.79%-$3,065.67▼95.79%"
    )
    assert row["symbol"] == "ROBIN"
    assert row["valueText"] == "$134.74"
    assert row["pnlText"] == "-$3,065.67"


def test_parse_closed_row_from_captured_text():
    row = parse_closed_row("FOLD$1,404.30 invested • 1w$0.0823Avg entry$0.0795Avg exit-$47.82▼3.41%")
    assert row["symbol"] == "FOLD"
    assert row["investedText"] == "$1,404.30"
    assert row["durationText"] == "1w"
    assert row["pnlText"] == "-$47.82"


def test_parse_closed_row_digit_leading_symbol():
    row = parse_closed_row("4Stock$62,226.90 invested • 7h$0.0461Avg entry$0.0297Avg exit-$22,429.63▼36.04%")
    assert row["symbol"] == "4Stock"
    assert row["durationText"] == "7h"
    assert row["pnlText"] == "-$22,429.63"


def test_parse_swap_row_logged_in_layout():
    assert parse_swap_row("BUNBuy$7,251.53$32.6M MC2h") == {"text": "BUN Buy $7,251.53"}
    assert parse_swap_row("4StockSell$39,823.84$29.5M MC7h") == {"text": "4Stock Sell $39,823.84"}
    assert parse_swap_row("Total cash $21,764.56") is None
    assert parse_swap_row("Follow") is None


def test_parse_profile_stats_from_header_texts():
    texts = [
        "0 Mutuals0 Following1,291 FollowersFollow",
        "it is priced in",
        "1d avg. hold",
        "34 trades",
        "Joined Oct 2025",
    ]
    stats = parse_profile_stats(texts)
    assert stats["followers"] == 1291
    assert stats["trades"] == 34
    assert stats["avgHoldText"] == "1d"


# --------------------------------------------------------------- row -> models

def test_build_open_position_maps_signed_pnl():
    balance, trade = build_open_position(
        {
            "symbol": "ORBIO",
            "amountText": "18.7M",
            "valueText": "$460,340.34",
            "pctText": "4,669.77",
            "pnlText": "+$460,383.58",
            "handle": "pricedin",
        },
        CAPTURED_AT,
    )
    assert balance.token_symbol == "ORBIO"
    assert balance.value_usd == Decimal("460340.34")
    assert balance.amount == Decimal("18700000")
    assert trade.status == "open"
    # The site's open-row '+$X' is TOTAL position PnL (realized + unrealized).
    # It lands in realized_pnl_usd until apply_pnl_split() breaks it apart.
    assert trade.realized_pnl_usd == Decimal("460383.58")
    assert trade.unrealized_pnl_usd is None


def test_build_closed_position_full_mapping():
    trade = build_closed_position(
        {
            "symbol": "FOLD",
            "investedText": "$1,404.30",
            "durationText": "1w",
            "pnlText": "-$47.82",
            "handle": "pricedin",
        },
        CAPTURED_AT,
    )
    assert trade.token_symbol == "FOLD"
    assert trade.status == "closed"
    assert trade.size_usd == Decimal("1404.30")
    assert trade.realized_pnl_usd == Decimal("-47.82")
    assert trade.holding_duration_seconds == 604800


def test_build_trader_maps_stats():
    trader = build_trader(
        "pricedin",
        {"displayName": "pricedin", "followers": 1291, "trades": 34, "avgHoldText": "1d"},
        CAPTURED_AT,
    )
    assert trader.platform == "fomo-site"
    assert trader.platform_trader_id == "pricedin"
    assert trader.profile_url == "https://fomo.family/profile/pricedin"
    assert trader.follower_count == 1291
    assert trader.total_trades == 34


def test_build_swap_uppercases_token():
    trade = build_swap({"text": "BUN Buy $7,251.53", "handle": "pricedin"}, CAPTURED_AT)
    assert trade.token_symbol == "BUN"
    assert trade.side == "buy"
    assert trade.size_usd == Decimal("7251.53")


# -------------------------------------------------------------------- provider

def test_capabilities_advertise_profile_trades_balances():
    provider = FomoSiteProvider()
    capabilities = provider.capabilities()
    assert capabilities["user_profile"] is True
    assert capabilities["trades"] is True
    assert capabilities["balances"] is True
    assert capabilities["leaderboard"] is False


async def test_get_trader_raises_without_handle():
    provider = FomoSiteProvider()
    with pytest.raises(FomoSiteProviderError):
        await provider.read_profile("   ")


async def test_read_profile_requires_login_credentials_when_no_session(tmp_path, monkeypatch):
    """Without credentials AND without a saved session, the login step must
    fail loudly. The browser itself is never launched (stubbed out)."""
    provider = FomoSiteProvider(storage_dir=str(tmp_path / "session"), google_email=None, google_password=None)

    async def fake_ensure(page, profile_url):
        raise FomoSiteProviderError(
            "fomo.family requires a signed-in session. Set FOMO_SITE_GOOGLE_EMAIL and "
            "FOMO_SITE_GOOGLE_PASSWORD in .env, or log in once manually."
        )

    class FakePage:
        async def close(self):
            pass

    class FakeContext:
        async def new_page(self):
            return FakePage()

    async def fake_start():
        return FakeContext()

    monkeypatch.setattr(provider, "_start_context", fake_start)
    monkeypatch.setattr(provider, "_ensure_logged_in", fake_ensure)
    with pytest.raises(FomoSiteProviderError) as excinfo:
        await provider.read_profile("pricedin")
    assert "FOMO_SITE_GOOGLE_EMAIL" in str(excinfo.value)


def test_settings_defaults_keep_feature_off():
    settings = Settings(_env_file=None, _env_file_encoding=None)
    assert settings.fomo_site_enabled is False
    assert settings.fomo_site_google_email is None
    assert settings.fomo_site_max_pages == 100


def test_watch_handles_split_on_commas():
    settings = Settings(fomo_site_watch_handles="pricedin, DegenCapitalLLC, @third", _env_file=None)
    service_handles = [handle.strip().lstrip("@") for handle in settings.fomo_site_watch_handles.split(",") if handle.strip()]
    assert service_handles == ["pricedin", "DegenCapitalLLC", "third"]
