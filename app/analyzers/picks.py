"""Token picks: score a candidate from every kind of stored data, plan target / stop, check the result, learn from it (pure functions).

Nothing here predicts the future. A pick is "the evidence lines up better than usual"; its targets and stop come from how
earlier picks actually moved, and every closed pick adjusts how much each kind of evidence is trusted.

Result of a pick (decided from candles that opened after the entry, a candle that touches both target and stop counts as the stop):
  ``target2`` / ``target1``  - price reached the target before the stop      -> win
  ``stopped``                - price reached the stop first                  -> loss
  ``expired``                - neither within the horizon: win if above entry by the cost, else loss
  ``nodata``                 - no usable candles                              -> not counted either way
"""

from __future__ import annotations

import math
import statistics
from typing import Any

HORIZON_HOURS = 48
COST = 0.03                                  # round-trip cost assumed when judging an expired pick
DEFAULT_MODEL: dict[str, Any] = {
    "version": 0, "min_score": 50.0, "target1": 0.25, "target2": 0.60, "stop": 0.18, "weights": {}, "closed": 0, "lessons": {},
}
# Base weight of every kind of evidence (points). A learned multiplier (0.5-1.5) scales each one.
# Calibrated on a replay of ~800 stored consensus signals (5 days): hit rate (target before stop) was 24% with 2 independent buyers, 34% with 3 and
# about 50% with 4 or more; buys under $2k were noise (26% vs 42-47%); the consensus score itself and the buy/sell ratio did NOT separate winners.
# So breadth (number of independent buyers) and real money carry the weight, the score and net-ratio only a little.
BASE = {
    "breadth": 24,          # how many INDEPENDENT smart-money wallets bought (the best predictor in the replay)
    "volume": 10,           # how much real money smart money put in (dust buys are noise)
    "consensus": 8,         # score of the consensus engine (weak predictor on its own)
    "good_traders": 18,     # wallets from the good-trader database (enter before pumps, exit before dumps) are buying
    "net_buying": 4,        # smart money bought more than it sold (did not separate winners in the replay)
    "liquidity": 10,        # enough liquidity to enter and exit
    "risk": 12,             # low risk score / clean security flags
    "holders": 8,           # healthy holder structure (distribution, few snipers/bundlers)
    "history": 8,           # liquidity stable and holders growing in our own snapshots
    "momentum": 12,         # not already vertical: the move is early
}
HARD_MIN_LIQUIDITY = 30_000.0
MIN_INDEPENDENT = 4                           # replay: 24% hit rate with 2 buyers, ~50% with 4+
MIN_SMART_BUY_USD = 2_000.0                   # replay: 26% hit rate under $2k of smart-money buying, 42-47% above
MAX_ONE_HOUR_CHANGE = 150.0                  # % - after this the move is already over for a latecomer


MAX_RUG_RATIO = 0.30                          # GMGN rug_ratio: above this the token looks like a rug (same line as the safety gate)
MAX_DEV_HOLD = 0.10                           # the creator still holds 10%+ of the supply: he can dump it on buyers
MAX_IMAGE_COPIES = 20                         # the token's image is used by 20+ tokens: a copy-paste project (2 of our 3 Robinhood losses)
MAX_ENTRAPMENT = 0.40                         # 40%+ of the top traders are stuck at a loss (4 of our 5 stopped picks had it; one winner too)
MAX_SNIPER_HOLD = 0.15                        # snipers hold 15%+ of the supply (GMGN due-diligence rule; one of our losers had 45%)
MAX_BOT_SHARE = 0.85                          # 85%+ of the traders are bots: wash-like volume
MAX_ENTRY_PREMIUM = 1.0                       # the price doubled since smart money bought: the move is over for a latecomer
VETO_DRAWDOWN = 0.60                          # 60%+ below the last day's high
EXIT_MIN_WALLETS, EXIT_MIN_USD, EXIT_SHARE = 3, 1_000.0, 0.5   # smart exit: 3+ wallets sold at least $1k and half of what they had bought
MIN_VOLUME_RATIO = 0.20                       # volume of the last 5 h under 20% of the 5 h before: the crowd already left (GMGN's own test: 5x more common on rugs)


def dev_rug_reasons(f: dict[str, Any]) -> list[str]:
    """Rug and developer red flags that always block (they are risks by themselves, no statistics needed).
    A missing field never blocks (and never passes): it is simply not judged."""
    out = []
    rug = f.get("rug_ratio")
    if rug is not None and rug >= MAX_RUG_RATIO:
        out.append(f"rug risk: GMGN rug_ratio {rug:.2f}")
    if f.get("creator_hold_rate") is not None and f["creator_hold_rate"] >= MAX_DEV_HOLD:
        out.append(f"the developer still holds {f['creator_hold_rate']:.0%} of the supply")
    return out


def shadow_flags(f: dict[str, Any]) -> list[str]:
    """Warning signs whose threshold is NOT proven on our own results. They do not block a pick: they are stored with it, so after
    enough picks ``replay_gates`` can show whether flagged picks really did worse (our first look was biased: the numbers were
    measured after the price had already moved, and the chart and volume checks showed no effect on 126 past signals)."""
    out = []
    if f.get("image_dup_count") is not None and f["image_dup_count"] >= MAX_IMAGE_COPIES:
        out.append(f"copy-paste project: its image is used by {f['image_dup_count']:.0f} tokens")
    if f.get("entrapment_rate") is not None and f["entrapment_rate"] >= MAX_ENTRAPMENT:
        out.append(f"{f['entrapment_rate']:.0%} of the top traders are trapped at a loss")
    if f.get("sniper70_hold_rate") is not None and f["sniper70_hold_rate"] >= MAX_SNIPER_HOLD:
        out.append(f"snipers hold {f['sniper70_hold_rate']:.0%} of the supply")
    if f.get("bot_degen_rate") is not None and f["bot_degen_rate"] >= MAX_BOT_SHARE:
        out.append(f"{f['bot_degen_rate']:.0%} of the traders are bots: the volume is not real demand")
    if f.get("entry_premium") is not None and f["entry_premium"] >= MAX_ENTRY_PREMIUM:
        out.append(f"the price is already {f['entry_premium']:+.0%} above where smart money bought")
    if f.get("volume_ratio") is not None and f["volume_ratio"] < MIN_VOLUME_RATIO:
        out.append(f"volume fell to {f['volume_ratio']:.0%} of the hours before")
    return out


def chart_veto(candles: list[dict[str, float]] | None, bucket: int = 3) -> list[str]:
    """Reasons the last day of candles says "do not enter now" (15-minute bars from the 5-minute candles). Empty when it looks fine or
    there are too few candles to judge. Rules follow GMGN's chart-pattern read: a falling knife, a volume-backed dump, a high on fading volume."""
    bars = _bars(candles, bucket)
    if len(bars) < 24:
        return []
    window = bars[-96:]
    high = max(b["h"] for b in window)
    last = window[-1]
    out = []
    if high > 0 and (high - last["c"]) / high > VETO_DRAWDOWN:
        out.append(f"down {(high - last['c']) / high:.0%} from its recent high: a falling knife")
    avg_vol = sum(b["v"] for b in window[-21:-1]) / 20
    if avg_vol > 0 and last["v"] / avg_vol > 3 and last["c"] < last["o"]:
        out.append("the last 15 minutes were a heavy-volume red candle: a dump in progress")
    recent_v, before_v = sum(b["v"] for b in window[-4:]) / 4, avg_vol
    if high > 0 and last["c"] >= 0.98 * high and before_v > 0 and recent_v / before_v < 0.5:
        out.append("a new high on fading volume: the buyers are thinning out")
    return out


def _bars(candles: list[dict[str, float]] | None, bucket: int) -> list[dict[str, float]]:
    if not candles:
        return []
    start = len(candles) % bucket
    bars = []
    for i in range(start, len(candles) - bucket + 1, bucket):
        grp = candles[i:i + bucket]
        bars.append({"o": grp[0]["o"], "h": max(c["h"] for c in grp), "l": min(c["l"] for c in grp), "c": grp[-1]["c"], "v": sum(c.get("v", 0.0) for c in grp)})
    return bars


def entry_premium(entry: float | None, buys: list[tuple[float, float]]) -> float | None:
    """How far the entry price is above the average price smart money paid (weighted by dollars). ``None`` when unknown."""
    total = sum(usd for _, usd in buys)
    if not entry or total <= 0:
        return None
    cost = sum(price * usd for price, usd in buys) / total
    return entry / cost - 1 if cost > 0 else None


def smart_exit(sells: list[tuple[str, float]], bought_usd: float | None) -> dict[str, Any] | None:
    """Several smart-money wallets selling an open pick's token: ``sells`` are (wallet, usd) after the pick was made."""
    wallets = {w for w, usd in sells if usd and usd > 0}
    total = sum(usd for _, usd in sells if usd)
    floor = max(EXIT_MIN_USD, EXIT_SHARE * (bought_usd or 0))
    if len(wallets) >= EXIT_MIN_WALLETS and total >= floor:
        return {"wallets": len(wallets), "sold_usd": round(total, 2)}
    return None


def volume_ratio(candles: list[dict[str, float]] | None, bucket: int = 3, window: int = 20) -> float | None:
    """Average volume of the last ``window`` bars over the ``window`` before (5-minute candles are grouped into 15-minute bars).
    ``None`` when there are not enough candles to judge."""
    if not candles:
        return None
    bars = [sum(c.get("v", 0.0) for c in candles[i:i + bucket]) for i in range(len(candles) % bucket, len(candles) - bucket + 1, bucket)]
    if len(bars) < 2 * window:
        return None
    recent, before = sum(bars[-window:]) / window, sum(bars[-2 * window:-window]) / window
    return recent / before if before > 0 else None


def gate(f: dict[str, Any]) -> list[str]:
    """Reasons this token must never be picked, whatever its score."""
    out = dev_rug_reasons(f)
    if f.get("is_honeypot"):
        out.append("honeypot flag")
    if f.get("is_wash_trading"):
        out.append("wash trading flag")
    if f.get("blocked"):
        out.append("blocked by the safety gate")
    if f.get("risk_level") == "critical":
        out.append("risk engine: critical")
    if f.get("liquidity_removal") in ("confirmed", "potential"):
        out.append(f"liquidity removal ({f['liquidity_removal']})")
    if f.get("liquidity_usd") is None or f["liquidity_usd"] < HARD_MIN_LIQUIDITY:
        out.append("liquidity unknown or below the minimum")
    if f.get("entry_price") is None:
        out.append("no entry price")
    if (f.get("net_usd") or 0) < 0:
        out.append("smart money is net selling")
    if (f.get("change_1h") or 0) > MAX_ONE_HOUR_CHANGE:
        out.append("already up too much in the last hour")
    if (f.get("independent_buyers") or 0) < MIN_INDEPENDENT:
        out.append(f"fewer than {MIN_INDEPENDENT} independent smart-money buyers")
    if (f.get("buy_usd") or 0) < MIN_SMART_BUY_USD:
        out.append(f"smart money bought less than ${MIN_SMART_BUY_USD:,.0f} in total")
    return out


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def factor_values(f: dict[str, Any]) -> dict[str, float | None]:
    """0..1 strength of each kind of evidence; ``None`` = unknown (contributes nothing and is listed as missing)."""
    v: dict[str, float | None] = {}
    n_ind = f.get("independent_buyers")
    v["breadth"] = None if n_ind is None else _clamp((n_ind - 2) / 6)
    buy_total = f.get("buy_usd")
    v["volume"] = None if buy_total is None else _clamp(math.log10(max(buy_total, 1) / MIN_SMART_BUY_USD) / 1.3)
    v["consensus"] = _clamp((f.get("consensus_score") or 0) / 80) if f.get("consensus_score") is not None else None
    n = f.get("good_trader_buyers")
    v["good_traders"] = None if n is None else _clamp(n / 3)
    net, buy = f.get("net_usd"), f.get("buy_usd")
    v["net_buying"] = None if net is None or not buy else _clamp(net / buy)
    liq = f.get("liquidity_usd")
    v["liquidity"] = None if liq is None else _clamp((liq - HARD_MIN_LIQUIDITY) / 180_000)
    if f.get("risk_score") is not None:
        v["risk"] = _clamp(1 - float(f["risk_score"]) / 70)
    else:
        v["risk"] = None
    parts = []
    if f.get("top10_holder_rate") is not None:
        parts.append(_clamp(1 - (float(f["top10_holder_rate"]) - 0.15) / 0.5))
    if f.get("bundler_rate") is not None:
        parts.append(_clamp(1 - float(f["bundler_rate"]) / 0.3))
    if f.get("sniper_count") is not None:
        parts.append(_clamp(1 - float(f["sniper_count"]) / 15))
    v["holders"] = sum(parts) / len(parts) if parts else None
    hist = f.get("history_snapshots") or 0
    v["history"] = None if hist < 3 else (0.0 if f.get("holder_growth") == "abnormal" else 1.0 if f.get("liquidity_trend_ok") else 0.4)
    ch = f.get("change_1h")
    v["momentum"] = None if ch is None else _clamp(1 - max(0.0, ch - 30) / 120) if ch >= -10 else 0.2
    return v


def score_pick(f: dict[str, Any], model: dict[str, Any] | None = None) -> dict[str, Any]:
    """Score 0-100 from the evidence that is known, rescaled so unknown evidence is neither a bonus nor a free pass."""
    model = {**DEFAULT_MODEL, **(model or {})}
    mult = model.get("weights") or {}
    values = factor_values(f)
    contributions, got, possible, missing = [], 0.0, 0.0, []
    for name, base in BASE.items():
        w = base * float(mult.get(name, 1.0))
        val = values[name]
        if val is None:
            missing.append(name)
            continue
        got += w * val
        possible += w
        contributions.append({"factor": name, "strength": round(val, 3), "points": round(w * val, 1), "max_points": round(w, 1), "weight_multiplier": round(float(mult.get(name, 1.0)), 2)})
    known_share = possible / sum(BASE[n] * float(mult.get(n, 1.0)) for n in BASE)
    raw = got / possible * 100 if possible else 0.0
    score = raw * (0.5 + 0.5 * known_share)                      # a pick resting on little evidence is discounted
    return {"score": round(score, 1), "known_share": round(known_share, 2), "contributions": contributions, "missing": missing}


def base_levels(model: dict[str, Any] | None, risk_score: float | None) -> tuple[float, float, float]:
    """Target 1, target 2 and stop as fractions, learned from how earlier picks actually moved (``learn``)."""
    model = {**DEFAULT_MODEL, **(model or {})}
    stop = float(model["stop"]) * (0.8 if risk_score is not None and risk_score >= 45 else 1.0)
    return float(model["target1"]), float(model["target2"]), stop


def plan_levels(entry: float, risk_score: float | None, model: dict[str, Any] | None = None,
                candles: list[dict[str, float]] | None = None) -> dict[str, Any]:
    """Target 1, target 2 and stop for one token.

    The starting point is measured, not chosen: the levels learned from how earlier picks moved. With enough candles the token's
    own chart then moves each level to where this token's support, resistance and noise are (``evidence_levels``).
    ``evidence`` says, per level, what it rests on; ``baseline`` keeps the learned levels so both can be judged on every pick."""
    t1, t2, stop = base_levels(model, risk_score)
    baseline = {"target1": entry * (1 + t1), "target2": entry * (1 + t2), "stop": entry * (1 - stop)}
    chart = evidence_levels(entry, candles, (t1, t2, stop)) if candles else None
    if chart and chart.get("reject"):
        return {**baseline, "baseline": baseline, "reject": chart["reject"], "evidence": {"method": "rejected", "reason": chart["reject"]}}
    if chart:
        return {**chart, "baseline": baseline}
    why = f"not enough candles to read this token's chart ({len(candles or [])}): the levels learned from earlier picks"
    return {**baseline, "baseline": baseline,
            "evidence": {"method": "learned", "stop": why, "target1": why, "target2": why}}


LEVEL_CANDLES = 24      # at least two hours of 5-minute candles before the chart is read
SUPPORT_BAND = (0.08, 0.30)   # a support closer than 8% is inside memecoin noise, one further than 30% is no stop at all
STOP_MAX = 0.35
NOISE_ATR = 2.0         # a stop closer than this many average candle ranges is hit by ordinary noise
RESISTANCE_FROM = 0.10  # a resistance nearer than +10% is not worth a trade's costs
MIN_REWARD_RISK = 0.8   # target 1 must be at least 0.8x the distance to the stop, or the trade is not worth taking


def atr_pct(candles: list[dict[str, float]], period: int = 14) -> float | None:
    """Average true range of the last ``period`` candles as a share of the last close."""
    if len(candles) < period + 1:
        return None
    trs = [max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])) for p, c in zip(candles[-period - 1:-1], candles[-period:], strict=True)]
    last = candles[-1]["c"]
    return sum(trs) / len(trs) / last if last > 0 else None


def swing_points(candles: list[dict[str, float]], k: int = 3) -> tuple[list[float], list[float]]:
    """Swing highs / lows: a candle whose high (low) is the extreme of the k candles on each side - where price turned before."""
    highs, lows = [], []
    for i in range(k, len(candles) - k):
        window = candles[i - k:i + k + 1]
        if candles[i]["h"] >= max(c["h"] for c in window):
            highs.append(candles[i]["h"])
        if candles[i]["l"] <= min(c["l"] for c in window):
            lows.append(candles[i]["l"])
    return highs, lows


def _zones(prices: list[float], width: float) -> list[dict[str, float]]:
    """Merge nearby turning points into zones (price, touches): a level price turned at several times is stronger."""
    zones: list[dict[str, float]] = []
    for p in sorted(prices):
        if zones and p <= zones[-1]["price"] * (1 + width):
            z = zones[-1]
            z["price"] = (z["price"] * z["touches"] + p) / (z["touches"] + 1)
            z["touches"] += 1
        else:
            zones.append({"price": p, "touches": 1})
    return zones


def evidence_levels(entry: float, candles: list[dict[str, float]], base: tuple[float, float, float] = (0.25, 0.60, 0.18)) -> dict[str, Any] | None:
    """The learned levels ``base`` (t1, t2, stop) adjusted to this token's own last 24h chart; None with too few candles.

    * stop: just beyond the nearest support 8-30% below the entry (half an ATR past it); without such a support the learned stop.
      Never inside 2x the token's average candle range (ATR) - a stop inside normal noise is hit by chance. At most 35%.
    * target 1: just under the first resistance (swing-high zone or the 24h high) between +10% and 1.2x the learned target -
      sellers showed up there before; without one in that range, the learned target.
    * target 2: just under the next resistance up to +150%, else the learned target 2.
    A replay of 22 stored signals with enough history gave the same hit rate as the learned levels alone (32%); the radar keeps
    judging both on every pick (``baseline``) so the better one shows in its own results.
    """
    if entry <= 0 or len(candles) < LEVEL_CANDLES:
        return None
    atr = atr_pct(candles)
    if not atr:
        return None
    t1, t2, stop = base
    highs, lows = swing_points(candles)
    recent_low = min(c["l"] for c in candles[-12:])                                       # the last hour
    supports = sorted({p for p in lows + [recent_low] if p < entry}, reverse=True)
    in_band = [p for p in supports if SUPPORT_BAND[0] <= 1 - p / entry <= SUPPORT_BAND[1]]
    if in_band:
        support = in_band[0]
        stop = 1 - support / entry + 0.5 * atr
        stop_basis = f"just under the support at {support:.8g} ({(support / entry - 1) * 100:+.1f}%), half an ATR below it"
    else:
        support = None
        stop_basis = f"no support 8-30% below the entry: the stop learned from earlier picks ({stop * 100:.0f}%)"
    if NOISE_ATR * atr > STOP_MAX:
        return {"reject": f"too volatile: its normal 5-minute swings ({atr * 100:.0f}% per candle) need a stop wider than {STOP_MAX * 100:.0f}%"}
    if stop < NOISE_ATR * atr:
        stop = NOISE_ATR * atr
        stop_basis = f"{NOISE_ATR:g}x this token's average candle range ({stop * 100:.1f}%): a closer stop would be hit by normal noise"
    stop = min(stop, STOP_MAX)

    zones = [z for z in _zones(highs + [max(c["h"] for c in candles)], max(atr, 0.02)) if z["price"] > entry]
    near = [z for z in zones if RESISTANCE_FROM <= z["price"] / entry - 1 <= t1 * 1.2]
    if near:
        t1 = max(near[0]["price"] / entry - 1 - 0.25 * atr, RESISTANCE_FROM)
        t1_basis = f"just under the resistance at {near[0]['price']:.8g}: price turned down there {int(near[0]['touches'])}x in the last 24h"
    else:
        t1_basis = f"no resistance between +10% and +{base[0] * 120:.0f}%: the target learned from earlier picks ({t1 * 100:.0f}%)"
    far = [z for z in zones if t1 + 0.10 <= z["price"] / entry - 1 - 0.25 * atr <= 1.5]
    if far and far[0]["price"] / entry - 1 - 0.25 * atr < t2:
        t2 = far[0]["price"] / entry - 1 - 0.25 * atr
        t2_basis = f"just under the next resistance at {far[0]['price']:.8g} ({int(far[0]['touches'])}x)"
    else:
        t2_basis = f"the target 2 learned from earlier picks ({t2 * 100:.0f}%): no nearer resistance in the data"
    t2 = max(t2, t1 + 0.10)
    if t1 / stop < MIN_REWARD_RISK:
        return {"reject": f"poor reward/risk: resistance at +{t1 * 100:.0f}% but the stop must be {stop * 100:.0f}% away ({t1 / stop:.1f}x)"}
    return {
        "target1": entry * (1 + t1), "target2": entry * (1 + t2), "stop": entry * (1 - stop),
        "evidence": {"method": "chart", "candles": len(candles), "atr_pct": round(atr * 100, 2),
                     "support": support, "resistances": [round(z["price"], 12) for z in zones[:4]],
                     "stop": stop_basis, "target1": t1_basis, "target2": t2_basis, "reward_risk": round(t1 / stop, 2) if stop else None},
    }


def evaluate_pick(entry_ts: float, levels: dict[str, float], entry: float, candles: list[dict[str, float]], now: float, resolution: int,
                  horizon_hours: float = HORIZON_HOURS) -> dict[str, Any]:
    """Walk the candles that opened after the entry and closed before ``now``; first level touched decides. No look-ahead."""
    end = entry_ts + horizon_hours * 3600
    usable = sorted((c for c in candles if c["t"] >= entry_ts and c["t"] + c.get("r", resolution) <= now and c["t"] < end), key=lambda c: c["t"])
    out: dict[str, Any] = {"status": "open", "result": None, "max_price": None, "min_price": None, "final_price": None, "hit_at": None, "candles": len(usable)}
    if not usable:
        if now >= end:
            out.update(status="closed", result="nodata")
        return out
    out["max_price"], out["min_price"], out["final_price"] = max(c["h"] for c in usable), min(c["l"] for c in usable), usable[-1]["c"]
    for c in usable:
        hit = "stopped" if c["l"] <= levels["stop"] else "target2" if c["h"] >= levels["target2"] else "target1" if c["h"] >= levels["target1"] else None
        if hit:                                                # the stop wins a tie inside one candle
            out.update(status="closed", result=hit, hit_at=c["t"])
            # the path ends at the hit: later candles must not colour the post-mortem or the learned stop
            seen = [x for x in usable if x["t"] <= c["t"]]
            out["max_price"], out["min_price"], out["final_price"] = max(x["h"] for x in seen), min(x["l"] for x in seen), c["c"]
            return out
    if now >= end:
        final = out["final_price"]
        out.update(status="closed", result="expired" if final is not None else "nodata")
        out["expired_win"] = bool(final and final / entry - 1 > COST)
    return out


def is_win(result: str | None, expired_win: bool | None = None) -> bool | None:
    if result in ("target1", "target2"):
        return True
    if result == "stopped":
        return False
    if result == "expired":
        return bool(expired_win)
    return None


def realised_return(result: str | None, entry: float, levels: dict[str, float], final_price: float | None) -> float | None:
    """What a trader following the plan exactly would have made (exit at the level that was hit, cost included)."""
    if result in ("target1", "target2"):
        r = levels[result] / entry - 1
    elif result == "stopped":
        r = levels["stop"] / entry - 1
    elif result == "expired" and final_price:
        r = final_price / entry - 1
    else:
        return None
    return round(r - COST, 4)


def lesson(f: dict[str, Any], outcome: dict[str, Any], entry: float, hours_to_hit: float | None) -> list[str]:
    """Why a losing pick probably failed - rule-based and only from numbers we stored; never a guess about intent."""
    reasons = []
    if (f.get("change_1h") or 0) > 60:
        reasons.append("entered after a big one-hour run-up")
    if hours_to_hit is not None and hours_to_hit < 2:
        reasons.append("stopped within two hours (fast failure)")
    if (f.get("liquidity_usd") or 0) < 50_000:
        reasons.append("thin liquidity")
    if (f.get("good_trader_buyers") or 0) == 0:
        reasons.append("no good-trader wallets were involved")
    if (f.get("independent_buyers") or 0) <= 4:
        reasons.append("only the minimum four independent buyers")
    if f.get("risk_score") is not None and f["risk_score"] >= 40:
        reasons.append("elevated risk score")
    if outcome.get("max_price") and outcome["max_price"] / entry - 1 >= 0.12:
        reasons.append("it did rise 12%+ first: the target may be too far")
    return reasons or ["no stored factor stands out"]


def learn(closed: list[dict[str, Any]], model: dict[str, Any]) -> dict[str, Any]:
    """New model from closed picks: ``closed`` items carry ``win`` (bool), ``contributions`` (as stored), ``score``, ``max_gain``, ``max_loss``.

    * a factor's multiplier moves toward how much better picks with a strong reading of it did than the rest (needs >= 10 of each side,
      smoothed toward the overall win rate, limited to 0.5-1.5);
    * target 1 = the 40th percentile of the best gain picks reached, stop = the 75th percentile of the dip picks that later hit target (needs >= 15);
    * min_score rises by 5 (max 80) when picks scoring within 10 points above it win less than a third of the time (needs >= 10 of them), and falls back otherwise."""
    model = {**DEFAULT_MODEL, **model}
    judged = [c for c in closed if c.get("win") is not None]
    out = {**model, "closed": len(judged), "version": int(model.get("version", 0)) + 1}
    if len(judged) < 10:
        out["note"] = "fewer than 10 judged picks: the defaults stay in force"
        return out
    overall = sum(c["win"] for c in judged) / len(judged)
    weights: dict[str, float] = {}
    for name in BASE:
        strong = [c for c in judged if any(x["factor"] == name and x["strength"] >= 0.6 for x in c.get("contributions", []))]
        weak = [c for c in judged if c not in strong]
        if len(strong) < 10 or len(weak) < 10:
            continue
        wr_strong = (sum(c["win"] for c in strong) + 5 * overall) / (len(strong) + 5)
        wr_weak = (sum(c["win"] for c in weak) + 5 * overall) / (len(weak) + 5)
        weights[name] = round(_clamp(1 + (wr_strong - wr_weak) * 1.5, 0.5, 1.5), 2)
    out["weights"] = weights
    if len(judged) >= 15:
        gains = sorted(c["max_gain"] for c in judged if c.get("max_gain") is not None)
        if len(gains) >= 15:
            out["target1"] = round(_clamp(gains[int(len(gains) * 0.4)], 0.12, 0.6), 3)
            out["target2"] = round(max(out["target1"] * 2, out["target1"] + 0.2), 3)
        dips = sorted(c["max_loss"] for c in judged if c["win"] and c.get("max_loss") is not None)
        if len(dips) >= 8:
            out["stop"] = round(_clamp(dips[int(len(dips) * 0.75)] + 0.03, 0.10, 0.30), 3)
    floor = float(model["min_score"])
    mid = [c for c in judged if floor <= c.get("score", 0) < floor + 10]
    if len(mid) >= 10:
        wr = sum(c["win"] for c in mid) / len(mid)
        out["min_score"] = min(80.0, float(model["min_score"]) + 5) if wr < 1 / 3 else max(45.0, float(model["min_score"]) - 5) if wr > 0.55 else float(model["min_score"])
    tally: dict[str, int] = {}
    for c in judged:
        if not c["win"]:
            for reason in c.get("lesson", []):
                tally[reason] = tally.get(reason, 0) + 1
    out["lessons"] = dict(sorted(tally.items(), key=lambda kv: -kv[1])[:8])
    out["overall_win_rate"] = round(overall, 3)
    out["median_realised_return"] = round(statistics.median([c["realised"] for c in judged if c.get("realised") is not None] or [0]), 4)
    return out


def _dur(hours: float | None) -> str:
    if hours is None:
        return "?"
    if hours < 1:
        return f"{round(hours * 60)} min"
    return f"{int(hours)}h {round((hours % 1) * 60):02d}m"


def postmortem(p: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """A plain-language account of one pick: why it was made, what the price did, why it ended the way it did, what was weak at entry.

    ``p``: entry, target1/target2/stop, result, hours_to_close, max_price, min_price, final_price, features, contributions.
    ``after``: what the stored data shows after the entry: smart_buy_usd, smart_sell_usd, smart_sellers, liquidity_first / _min / _last, holders_first / _last.
    Every sentence comes from a stored number; nothing is guessed about intent."""
    entry = p["entry"]
    f = p.get("features") or {}
    peak = (p["max_price"] / entry - 1) if p.get("max_price") else None
    dip = (p["min_price"] / entry - 1) if p.get("min_price") else None
    result, hours = p.get("result"), p.get("hours_to_close")
    t1, t2, stop = (p["target1"] / entry - 1), (p["target2"] / entry - 1), (p["stop"] / entry - 1)
    happened: list[str] = []
    if result in ("target1", "target2"):
        lvl = t1 if result == "target1" else t2
        headline = f"Target {1 if result == 'target1' else 2} (+{lvl * 100:.0f}%) was reached after {_dur(hours)}."
        happened.append(headline)
        if dip is not None and dip < -0.05:
            happened.append(f"On the way it dipped to {dip * 100:.0f}% (the stop was {stop * 100:.0f}%), so the stop was not far away.")
        elif dip is not None:
            happened.append(f"It never dropped more than {abs(dip) * 100:.0f}% below the entry before getting there: a clean move.")
        if peak is not None and peak > lvl + 0.05:
            happened.append(f"The highest price seen was +{peak * 100:.0f}%, above the target: a trader who took profit at the target left some on the table.")
    elif result == "stopped":
        headline = f"The stop ({stop * 100:.0f}%) was hit after {_dur(hours)}."
        happened.append(headline)
        if peak is not None and peak >= 0.12:
            happened.append(f"It first rose to +{peak * 100:.0f}% and then reversed - it worked for a while, so the target may have been too far.")
        elif peak is not None:
            happened.append(f"The best it ever did was +{max(peak, 0) * 100:.0f}%: the idea never worked, the price went almost straight down.")
        if hours is not None and hours < 2:
            happened.append("It failed fast (under two hours), which usually means the entry came into selling, not before buying.")
    elif result == "expired":
        fin = (p["final_price"] / entry - 1) if p.get("final_price") else None
        headline = "Neither target nor stop was reached in the time window."
        happened.append(headline)
        if fin is not None:
            happened.append(f"At the end the price was {fin * 100:+.0f}% from the entry (peak {peak * 100:+.0f}%, low {dip * 100:+.0f}%)." if peak is not None and dip is not None else f"At the end the price was {fin * 100:+.0f}% from the entry.")
    else:
        headline = "Still open." if result is None else "No usable price data to judge this pick."
        happened.append(headline)
    after_lines: list[str] = []
    sells, buys = after.get("smart_sell_usd") or 0, after.get("smart_buy_usd") or 0
    if sells or buys:
        if sells > buys:
            n_s = after.get("smart_sellers", 0)
            after_lines.append(f"After the entry smart money SOLD ${sells:,.0f} ({n_s} wallet{'s' if n_s != 1 else ''}) and bought only ${buys:,.0f}: selling pressure from tracked wallets.")
        else:
            after_lines.append(f"After the entry smart money kept buying (${buys:,.0f} bought, ${sells:,.0f} sold).")
    else:
        after_lines.append("No smart-money trade of this token was stored after the entry.")
    lf, lm, ll = after.get("liquidity_first"), after.get("liquidity_min"), after.get("liquidity_last")
    if lf and lm is not None:
        if lm / lf < 0.7:
            after_lines.append(f"Liquidity fell from ${lf:,.0f} to ${lm:,.0f} ({(lm / lf - 1) * 100:.0f}%) - the pool was shrinking.")
        else:
            after_lines.append(f"Liquidity stayed healthy (${lf:,.0f} at entry, lowest ${lm:,.0f}, now ${ll or lm:,.0f}).")
    hf, hl = after.get("holders_first"), after.get("holders_last")
    if hf and hl:
        after_lines.append(f"Holders went from {hf:,} to {hl:,} ({(hl / hf - 1) * 100:+.0f}%).")
    contribs = p.get("contributions") or []
    strong = [c["factor"] for c in contribs if c["strength"] >= 0.7]
    weak = [c["factor"] for c in contribs if c["strength"] < 0.35]
    why = [f"Strong at entry: {', '.join(strong)}." if strong else "Nothing was strong at entry: the pick rested on average evidence.",
           f"Weak at entry: {', '.join(weak)}." if weak else "No evidence was weak at entry."]
    if f.get("good_trader_buyers") == 0:
        why.append("No good-trader-database wallet was in it.")
    if (f.get("change_1h") or 0) > 40:
        why.append(f"The price had already risen {f['change_1h']:.0f}% in the last hour when it was picked.")
    return {"headline": headline, "what_happened": happened, "after_entry": after_lines, "at_entry": why, "peak_pct": None if peak is None else round(peak * 100, 1),
            "dip_pct": None if dip is None else round(dip * 100, 1), "hours_to_close": None if hours is None else round(hours, 2)}
