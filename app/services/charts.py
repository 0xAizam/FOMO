"""Candlestick data, a rule-based trend read, and a PNG chart renderer.

The trend read is a plain description of what the candles show (direction, volume change,
breakouts, rejection wicks). It is not a prediction and not financial advice.
"""

from __future__ import annotations

import io
import time
from datetime import UTC, datetime
from typing import Any

from app.providers.gmgn import GmgnClient

RESOLUTIONS = ("1m", "5m", "15m", "1h", "4h")
RES_SECONDS = {"30s": 30, "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
WANTED_CANDLES = 96  # ask GMGN for roughly this much history
CACHE_SECONDS = 45
_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_candles(rows: list[dict[str, Any]]) -> list[dict[str, float]]:
    """GMGN rows (string numbers, millisecond times) -> sorted float candles in seconds."""
    candles = []
    for row in rows:
        t, o, h, low, c = (_num(row.get(k)) for k in ("time", "open", "high", "low", "close"))
        if None in (t, o, h, low, c) or h < low:
            continue
        candles.append({
            "t": int(t // 1000 if t > 1e11 else t), "o": o, "h": h, "l": low, "c": c,
            "v": _num(row.get("volume")) or 0.0,
        })
    candles.sort(key=lambda x: x["t"])
    return candles


def analyze_candles(candles: list[dict[str, float]]) -> dict[str, Any]:
    """Describe what the candles show. Needs at least 4 candles."""
    n = len(candles)
    if n < 4:
        return {"ok": False, "candles": n, "notes": ["Not enough candles yet (new token?)."]}
    closes = [c["c"] for c in candles]
    first_open, last = candles[0]["o"], closes[-1]
    change = (last / first_open - 1) * 100 if first_open else 0.0
    # Direction comes from the RECENT candles (least-squares slope of the last 24 closes, as a
    # total % over that stretch); the overall move since the window start is reported separately,
    # so a token that spiked early and then fell is not called "up".
    tail = closes[-24:]
    m = len(tail)
    mean_x, mean_y = (m - 1) / 2, sum(tail) / m
    denom = sum((i - mean_x) ** 2 for i in range(m)) or 1.0
    slope = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(tail)) / denom
    trend_pct = slope * (m - 1) / mean_y * 100 if mean_y else 0.0
    direction = "up" if trend_pct > 3 else "down" if trend_pct < -3 else "sideways"
    strength = "strong " if abs(trend_pct) > 15 else ""

    k = min(5, n)
    recent = (last / candles[-k]["o"] - 1) * 100 if candles[-k]["o"] else 0.0
    third = max(n // 3, 1)
    early_vol = sum(c["v"] for c in candles[:third]) / third
    late_vol = sum(c["v"] for c in candles[-third:]) / third
    volume_ratio = late_vol / early_vol if early_vol else None
    high, low = max(c["h"] for c in candles), min(c["l"] for c in candles)
    position = (last - low) / (high - low) if high > low else 0.5
    window = candles[-11:-1]
    breakout = bool(window) and last > max(c["h"] for c in window)
    breakdown = bool(window) and last < min(c["l"] for c in window)
    streak = 0
    colour = candles[-1]["c"] >= candles[-1]["o"]
    for candle in reversed(candles):
        if (candle["c"] >= candle["o"]) != colour:
            break
        streak += 1
    volatility = sum((c["h"] - c["l"]) / c["c"] for c in candles if c["c"]) / n * 100
    lc = candles[-1]
    body = abs(lc["c"] - lc["o"])
    upper_wick = lc["h"] - max(lc["c"], lc["o"])
    rejection = upper_wick > 2 * body and upper_wick / lc["c"] > 0.015 if lc["c"] else False

    from_high = (last / high - 1) * 100 if high else 0.0
    notes = [f"{strength}{direction}trend over the last {m} candles ({trend_pct:+.1f}%)"
             if direction != "sideways" else f"moving sideways over the last {m} candles ({trend_pct:+.1f}%)"]
    notes.append(
        f"{change:+.1f}% since the start of this window; "
        + ("near the window high" if from_high > -10 else f"{abs(from_high):.0f}% below the window high")
    )
    notes.append(f"last {k} candles {recent:+.1f}%")
    if volume_ratio is not None and abs(volume_ratio - 1) > 0.25:
        notes.append(f"volume {'rising' if volume_ratio > 1 else 'fading'} ({volume_ratio:.1f}x vs the start of the window)")
    if breakout:
        notes.append("price is breaking above the recent high")
    if breakdown:
        notes.append("price is breaking below the recent low")
    if streak >= 3:
        notes.append(f"{streak} {'green' if colour else 'red'} candles in a row")
    if rejection:
        notes.append("last candle has a long upper wick (selling into the high)")
    if position > 0.85 and direction == "up":
        notes.append("trading near the top of the range")
    elif position < 0.15 and direction == "down":
        notes.append("trading near the bottom of the range")
    return {
        "ok": True, "candles": n, "direction": direction, "change_pct": round(change, 2),
        "trend_pct": round(trend_pct, 2), "from_high_pct": round(from_high, 2), "recent_pct": round(recent, 2),
        "volume_ratio": round(volume_ratio, 2) if volume_ratio is not None else None,
        "range_high": high, "range_low": low, "range_position": round(position, 2),
        "breakout": breakout, "breakdown": breakdown, "streak": streak,
        "streak_color": "green" if colour else "red", "volatility_pct": round(volatility, 2),
        "rejection": rejection, "notes": notes,
    }


def multi_timeframe(analyses: dict[str, dict[str, Any]]) -> str:
    """One-line read of how the timeframes agree."""
    ok = {res: a for res, a in analyses.items() if a.get("ok")}
    if not ok:
        return "Not enough candle data on any timeframe yet."
    directions = {a["direction"] for a in ok.values()}
    parts = ", ".join(f"{res} {a['direction']} ({a['trend_pct']:+.1f}%)" for res, a in ok.items())
    if directions == {"up"}:
        verdict = "All timeframes point up."
    elif directions == {"down"}:
        verdict = "All timeframes point down."
    elif "up" in directions and "down" in directions:
        verdict = "Timeframes disagree (mixed signals)."
    else:
        verdict = "No clear trend on most timeframes."
    return f"{verdict} {parts}."


async def _elysium_candles(address: str, resolution: str) -> list[dict[str, float]]:
    from app.providers.gmgn import GmgnProviderError
    from app.providers.public_markets import PublicMarkets

    public = PublicMarkets()
    try:
        pools = await public.gecko_token_pools("elysium", address)
        if not pools or not pools[0].get("pool"):
            raise GmgnProviderError("no Elysium pool listed for this token")
        candles = await public.gecko_ohlcv("elysium", pools[0]["pool"], resolution, address, limit=WANTED_CANDLES)
    finally:
        await public.aclose()
    if candles is None:
        raise GmgnProviderError("GeckoTerminal did not return candles")
    return candles


async def get_chart(client: GmgnClient, chain: str, address: str, resolution: str = "5m") -> dict[str, Any]:
    """Candles + analysis for one timeframe (cached briefly)."""
    if resolution not in RES_SECONDS:
        raise ValueError(f"resolution must be one of {', '.join(RESOLUTIONS)}")
    key = (chain, address.lower(), resolution)
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    now = int(time.time())
    if chain == "elysium":  # no GMGN candles for Elysium: the token's deepest pool on GeckoTerminal, in USD
        candles = await _elysium_candles(address, resolution)
    else:
        rows = await client.market_kline(
            chain, address, resolution, since=now - WANTED_CANDLES * RES_SECONDS[resolution], until=now,
        )
        candles = normalize_candles(rows)
    result = {"chain": chain, "address": address, "resolution": resolution,
              "candles": candles, "analysis": analyze_candles(candles)}
    _cache[key] = (time.monotonic(), result)
    return result


# ------------------------------------------------------------------ PNG rendering

def _fmt_price(price: float) -> str:
    if price == 0:
        return "0"
    if abs(price) >= 1000:
        return f"{price:,.0f}"
    if abs(price) >= 1:
        return f"{price:.3f}".rstrip("0").rstrip(".")
    if abs(price) >= 1e-6:
        return f"{price:.8f}".rstrip("0").rstrip(".")
    return f"{price:.3e}"


def render_chart_png(candles: list[dict[str, float]], title: str, resolution: str, size=(960, 540)) -> bytes:
    """Dark candlestick chart with volume bars as PNG bytes (needs Pillow)."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = size
    image = Image.new("RGB", size, "#0b0e14")
    draw = ImageDraw.Draw(image)
    small, big = ImageFont.load_default(size=13), ImageFont.load_default(size=18)
    muted, grid, green, red = "#8b95a9", "#1a2030", "#3ecf8e", "#ff5c5c"
    left, right, top, bottom = 14, 92, 46, 58
    plot_w, plot_h = width - left - right, height - top - bottom
    vol_h = int(plot_h * 0.18)
    price_h = plot_h - vol_h - 8

    draw.text((left, 12), title, fill="#e6eaf2", font=big)
    if len(candles) < 2:
        draw.text((left, top + 20), "Not enough candles yet", fill=muted, font=big)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        return buffer.getvalue()

    lo, hi = min(c["l"] for c in candles), max(c["h"] for c in candles)
    pad = (hi - lo) * 0.05 or hi * 0.01
    lo, hi = (max(lo - pad, 0.0) if lo > 0 else lo - pad), hi + pad  # never show negative prices
    vmax = max(c["v"] for c in candles) or 1.0

    def y_of(price: float) -> float:
        return top + (hi - price) / (hi - lo) * price_h

    for i in range(5):
        price = lo + (hi - lo) * i / 4
        y = y_of(price)
        draw.line([(left, y), (left + plot_w, y)], fill=grid)
        draw.text((left + plot_w + 8, y - 7), _fmt_price(price), fill=muted, font=small)

    step = plot_w / len(candles)
    body_w = max(1, int(step * 0.7))
    for i, c in enumerate(candles):
        x = left + step * i + step / 2
        up = c["c"] >= c["o"]
        colour = green if up else red
        draw.line([(x, y_of(c["h"])), (x, y_of(c["l"]))], fill=colour)
        y1, y2 = y_of(max(c["o"], c["c"])), y_of(min(c["o"], c["c"]))
        draw.rectangle([x - body_w / 2, y1, x + body_w / 2, max(y2, y1 + 1)], fill=colour)
        vh = c["v"] / vmax * vol_h
        base = top + price_h + 8 + vol_h
        draw.rectangle([x - body_w / 2, base - vh, x + body_w / 2, base], fill=colour)

    last = candles[-1]["c"]
    ly = y_of(last)
    draw.line([(left, ly), (left + plot_w, ly)], fill="#f5c451")
    label = _fmt_price(last)
    draw.rectangle([left + plot_w + 4, ly - 9, width - 4, ly + 9], fill="#f5c451")
    draw.text((left + plot_w + 8, ly - 7), label, fill="#0b0e14", font=small)

    stamp = "%H:%M" if RES_SECONDS.get(resolution, 0) < 86400 else "%m-%d"
    for frac in (0, 0.33, 0.66, 1):
        idx = min(int(frac * (len(candles) - 1)), len(candles) - 1)
        x = left + step * idx + step / 2
        text = datetime.fromtimestamp(candles[idx]["t"], UTC).strftime(stamp)
        draw.text((x - 18, height - bottom + 14), text, fill=muted, font=small)
    draw.text((width - 90, 14), f"{resolution}  UTC", fill=muted, font=small)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()
