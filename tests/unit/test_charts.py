import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.models import Base
from app.providers.gmgn import GmgnClient
from app.services import charts, inspector
from app.services.charts import (
    _fmt_price,
    analyze_candles,
    get_chart,
    multi_timeframe,
    normalize_candles,
    render_chart_png,
)
from app.telegram.bot import TelegramHub
from tests.unit.test_telegram_hub import Conversation, settings

SOL = "GXjSWDoMQkDEbhon9ALxz8chUUsVKg3x8V3NajjDpump"


def candle(i, o, c, h=None, low=None, v=100.0, step=300):
    return {"t": 1_700_000_000 + i * step, "o": o, "c": c, "h": h or max(o, c) * 1.002,
            "l": low or min(o, c) * 0.998, "v": v}


def series(closes, volumes=None):
    out, prev = [], closes[0]
    for i, close in enumerate(closes):
        out.append(candle(i, prev, close, v=(volumes[i] if volumes else 100.0)))
        prev = close
    return out


def test_normalize_handles_gmgn_rows():
    rows = [
        {"time": 1_700_000_300_000, "open": "2", "high": "3", "low": "1", "close": "2.5", "volume": "10"},
        {"time": 1_700_000_000_000, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "5"},
        {"time": 1_700_000_600_000, "open": "x", "high": "2", "low": "1", "close": "1"},   # bad number
        {"time": 1_700_000_900_000, "open": "1", "high": "1", "low": "2", "close": "1"},   # high < low
    ]
    out = normalize_candles(rows)
    assert [c["t"] for c in out] == [1_700_000_000, 1_700_000_300]  # seconds, sorted, bad rows dropped
    assert out[0]["o"] == 1.0 and out[1]["v"] == 10.0


def test_uptrend_with_breakout_and_rising_volume():
    closes = [1.0 + 0.02 * i for i in range(20)] + [1.7]
    data = analyze_candles(series(closes, [100 + 10 * i for i in range(21)]))
    assert data["ok"] and data["direction"] == "up" and data["breakout"] is True
    assert data["volume_ratio"] > 1.25 and data["streak_color"] == "green"
    assert any("breaking above" in n for n in data["notes"]) and any("volume rising" in n for n in data["notes"])


def test_downtrend_and_breakdown():
    closes = [2.0 - 0.03 * i for i in range(20)] + [1.0]
    data = analyze_candles(series(closes))
    assert data["direction"] == "down" and data["breakdown"] is True and data["change_pct"] < -30


def test_sideways_market():
    closes = [1.0 + (0.004 if i % 2 else -0.004) for i in range(24)]
    data = analyze_candles(series(closes))
    assert data["direction"] == "sideways" and not data["breakout"]


def test_not_enough_candles_is_handled():
    assert analyze_candles(series([1, 1.1]))["ok"] is False
    assert analyze_candles([])["notes"]


def test_rejection_wick_is_called_out():
    base = series([1.0 + 0.01 * i for i in range(15)])
    last = base[-1]
    base[-1] = {**last, "h": last["c"] * 1.12}  # long upper wick on a small body
    assert analyze_candles(base)["rejection"] is True


def test_multi_timeframe_summary():
    up = {"ok": True, "direction": "up", "change_pct": 5.0, "trend_pct": 5.0}
    down = {"ok": True, "direction": "down", "change_pct": -4.0, "trend_pct": -4.0}
    assert multi_timeframe({"5m": up, "1h": up}).startswith("All timeframes point up")
    assert "disagree" in multi_timeframe({"5m": up, "1h": down})
    assert multi_timeframe({"5m": {"ok": False}}).startswith("Not enough")


def test_price_formatting():
    assert _fmt_price(1234.5) == "1,234" or _fmt_price(1234.5) == "1,235"
    assert _fmt_price(0.000543) == "0.000543" and _fmt_price(2.5) == "2.5"
    assert "e" in _fmt_price(0.0000000123)


def test_png_is_a_real_image():
    png = render_chart_png(series([1.0 + 0.01 * i for i in range(40)]), "TEST · sol", "5m")
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG" and image.size == (960, 540)
    assert len(image.getcolors(maxcolors=200000)) > 5  # candles, grid, text and volume were drawn
    empty = Image.open(io.BytesIO(render_chart_png([], "EMPTY", "1h")))
    assert empty.size == (960, 540)


class FakeKline(GmgnClient):
    def __init__(self):
        super().__init__(auto_install=False)
        self.calls = []

    async def market_kline(self, chain, address, resolution="1m", since=None, until=None):
        self.calls.append((chain, resolution, since, until))
        return [{"time": (1_700_000_000 + i * 300) * 1000, "open": str(1 + i * .01), "close": str(1.005 + i * .01),
                 "high": str(1.02 + i * .01), "low": str(.99 + i * .01), "volume": "10"} for i in range(30)]


async def test_get_chart_requests_history_and_caches():
    charts._cache.clear()
    client = FakeKline()
    data = await get_chart(client, "sol", SOL, "15m")
    assert len(data["candles"]) == 30 and data["analysis"]["ok"]
    _, res, since, until = client.calls[0]
    assert res == "15m" and until - since == 96 * 900  # about 96 candles of history
    await get_chart(client, "sol", SOL, "15m")
    assert len(client.calls) == 1  # served from the short cache
    with pytest.raises(ValueError):
        await get_chart(client, "sol", SOL, "7m")


def test_api_chart_endpoints(monkeypatch):
    import app.api.main as api
    from app.api.main import app

    monkeypatch.setattr(api, "get_settings", lambda: Settings(
        _env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_enabled=True))

    async def fake_resolve(address):
        return {"chain": "sol", "address": address, "symbol": "MOON"}

    async def fake_get_chart(client, chain, address, resolution="5m"):
        cs = series([1.0 + 0.01 * i for i in range(30)])
        return {"chain": chain, "address": address, "resolution": resolution, "candles": cs,
                "analysis": analyze_candles(cs)}

    monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    monkeypatch.setattr(charts, "get_chart", fake_get_chart)
    client = TestClient(app)  # no lifespan: never touches the real database
    data = client.get("/token/chart", params={"address": SOL, "resolution": "1h"}).json()
    assert data["chain"] == "sol" and data["symbol"] == "MOON" and data["resolution"] == "1h"
    assert len(data["candles"]) == 30 and data["analysis"]["direction"] == "up"
    png = client.get("/token/chart.png", params={"address": SOL})
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(png.content)).size == (960, 540)
    assert client.get("/token/chart", params={"address": SOL, "resolution": "9m"}).status_code == 422


async def test_telegram_chart_command(monkeypatch):
    from aiogram.types import Message

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    hub = TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user"),
                      async_sessionmaker(engine, expire_on_commit=False))

    async def fake_resolve(address):
        return {"chain": "sol", "address": address, "symbol": "MOON"}

    async def fake_get_chart(client, chain, address, resolution="5m"):
        cs = series([1.0 + 0.01 * i for i in range(30)])
        return {"chain": chain, "address": address, "resolution": resolution, "candles": cs,
                "analysis": analyze_candles(cs)}

    photos = []

    async def fake_photo(self, photo, caption=None, **kw):
        photos.append((photo.filename, caption))

    monkeypatch.setattr(inspector, "resolve_token", fake_resolve)
    monkeypatch.setattr(charts, "get_chart", fake_get_chart)
    chat = Conversation(monkeypatch, hub)
    monkeypatch.setattr(Message, "answer_photo", fake_photo)

    assert "Usage" in await chat.say("boss_user", "/chart")
    summary = await chat.say("boss_user", f"/chart {SOL}")
    assert [name for name, _ in photos] == ["chart_5m.png", "chart_15m.png", "chart_1h.png"]
    assert "All timeframes point up" in summary and "not a prediction" in summary
    photos.clear()
    await chat.say("boss_user", f"/chart {SOL} 15m")
    assert [name for name, _ in photos] == ["chart_15m.png"]
    assert "private" in (await chat.say("stranger_x", f"/chart {SOL}")).lower()
    await engine.dispose()


def test_a_spike_that_faded_is_not_called_an_uptrend():
    """Real case (MoonBoy): +16000% since the window start, but the last candles are falling."""
    closes = [0.001] + [0.16 - 0.004 * i for i in range(36)]
    data = analyze_candles(series(closes))
    assert data["change_pct"] > 1000 and data["direction"] == "down"
    assert any("below the window high" in n for n in data["notes"])
    assert not any(n.startswith("up") or "uptrend" in n for n in data["notes"])
