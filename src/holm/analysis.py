from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from statistics import mean


@dataclass
class Analysis:
    symbol: str
    direction: str
    score: int
    quality: str
    evidence: list[str] = field(default_factory=list)
    cautions: list[str] = field(default_factory=list)
    status: str = "NO_SIGNAL"
    chart_data: list[dict] = field(default_factory=list, repr=False)
    plan: dict | None = None
    timeframe_analyses: dict[str, Analysis] = field(default_factory=dict, repr=False)
    live_price: float | None = None
    specialist_diagnostics: dict | None = field(default=None, repr=False)
    score_breakdown: dict[str, int] = field(default_factory=dict)


def _swing_points(
    candles: list[dict], left: int = 2, right: int = 2
) -> tuple[list[int], list[int]]:
    highs, lows = [], []
    for i in range(left, len(candles) - right):
        high, low = candles[i]["high"], candles[i]["low"]
        if all(high > candles[j]["high"] for j in range(i-left, i)) and all(
            high >= candles[j]["high"] for j in range(i+1, i+right+1)
        ):
            highs.append(i)
        if all(low < candles[j]["low"] for j in range(i-left, i)) and all(
            low <= candles[j]["low"] for j in range(i+1, i+right+1)
        ):
            lows.append(i)
    return highs, lows


def _fvg_evidence(candles: list[dict]) -> list[str]:
    notes = []
    start = max(0, len(candles) - 12)
    for i in range(start, len(candles) - 2):
        first, third = candles[i], candles[i + 2]
        if first["high"] < third["low"]:
            lower, upper = first["high"], third["low"]
            inside = lower <= candles[-1]["close"] <= upper
            location = "price is inside zone" if inside else "zone not tested"
            notes.append(f"Candidate bullish FVG {lower:g}-{upper:g}; {location}")
        elif first["low"] > third["high"]:
            lower, upper = third["high"], first["low"]
            inside = lower <= candles[-1]["close"] <= upper
            location = "price is inside zone" if inside else "zone not tested"
            notes.append(f"Candidate bearish FVG {lower:g}-{upper:g}; {location}")
    return notes[-2:]


def _directional_unfilled_fvg(candles: list[dict], direction: str) -> str | None:
    """Return a directional, unfilled FVG only when its middle candle displaced price."""
    bodies = [abs(float(c["close"]) - float(c["open"])) for c in candles]
    start = max(1, len(candles) - 40)
    for index in range(start, len(candles) - 2):
        first, impulse, third = candles[index:index + 3]
        baseline = mean(bodies[max(0, index - 20):index])
        impulse_body = bodies[index + 1]
        if baseline <= 0 or impulse_body < baseline * 1.5:
            continue
        if direction == "BUY":
            if float(impulse["close"]) <= float(impulse["open"]):
                continue
            lower, upper = float(first["high"]), float(third["low"])
            if lower >= upper:
                continue
            fully_mitigated = any(
                float(item["low"]) <= lower for item in candles[index + 3:]
            )
            if not fully_mitigated:
                return f"Unfilled bullish FVG {lower:g}-{upper:g} follows bullish displacement"
        elif direction == "SELL":
            if float(impulse["close"]) >= float(impulse["open"]):
                continue
            lower, upper = float(third["high"]), float(first["low"])
            if lower >= upper:
                continue
            fully_mitigated = any(
                float(item["high"]) >= upper for item in candles[index + 3:]
            )
            if not fully_mitigated:
                return f"Unfilled bearish FVG {lower:g}-{upper:g} follows bearish displacement"
    return None


def _order_block_candidate(candles: list[dict], direction: str) -> str | None:
    if len(candles) < 25:
        return None
    bodies = [abs(c["close"] - c["open"]) for c in candles]
    baseline = mean(bodies[-21:-1])
    if baseline <= 0:
        return None
    last = candles[-1]
    if bodies[-1] < baseline * 1.5:
        return None
    prior_high = max(c["high"] for c in candles[-21:-1])
    prior_low = min(c["low"] for c in candles[-21:-1])
    if direction == "BUY" and last["close"] > last["open"] and last["close"] > prior_high:
        for candle in reversed(candles[-21:-1]):
            if candle["close"] < candle["open"]:
                return (
                    f"Candidate bullish OB at {candle['low']:g}-{candle['high']:g} "
                    "before bullish displacement"
                )
    if direction == "SELL" and last["close"] < last["open"] and last["close"] < prior_low:
        for candle in reversed(candles[-21:-1]):
            if candle["close"] > candle["open"]:
                return (
                    f"Candidate bearish OB at {candle['low']:g}-{candle['high']:g} "
                    "before bearish displacement"
                )
    return None


def analyze_candles(
    symbol: str, candles: list[dict], min_score: int = 75
) -> Analysis:
    """Conservative scoring; no fabricated entry, stop or target prices."""
    if len(candles) < 30:
        return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                        cautions=["At least 30 candles are required"])
    fields = ("open", "high", "low", "close", "volume")
    try:
        invalid = any(
            any(k not in c or not isfinite(float(c[k])) for k in fields)
            or float(c["high"]) < max(float(c["open"]), float(c["close"]))
            or float(c["low"]) > min(float(c["open"]), float(c["close"]))
            or float(c["high"]) < float(c["low"])
            or float(c["volume"]) < 0
            for c in candles
        )
    except (TypeError, ValueError):
        invalid = True
    if invalid:
        return Analysis(symbol, "NEUTRAL", 0, "INVALID_DATA",
                        cautions=["Malformed OHLCV candle values"])
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c["volume"]) for c in candles]
    fast, slow = mean(closes[-9:]), mean(closes[-21:])
    direction = "BUY" if fast > slow and closes[-1] > fast else (
        "SELL" if fast < slow and closes[-1] < fast else "NEUTRAL"
    )
    evidence, cautions, score = [], [], 0
    score_breakdown: dict[str, int] = {}
    if direction != "NEUTRAL":
        score += 20
        score_breakdown["mean_alignment"] = 20
        evidence.append(f"Short-term mean alignment supports {direction}")
    recent_high, recent_low = max(highs[-20:-1]), min(lows[-20:-1])
    if direction == "BUY" and closes[-1] > recent_high:
        score += 20
        score_breakdown["range_breakout"] = 20
        evidence.append("Close broke above prior 19-candle range")
    elif direction == "SELL" and closes[-1] < recent_low:
        score += 20
        score_breakdown["range_breakout"] = 20
        evidence.append("Close broke below prior 19-candle range")
    else:
        cautions.append("No confirmed close beyond the recent range")
    avg_volume = mean(volumes[-21:-1])
    if avg_volume > 0 and volumes[-1] > avg_volume * 1.5:
        score += 15
        score_breakdown["volume_expansion"] = 15
        evidence.append("Volume exceeds recent average by 50%")
    else:
        cautions.append("No material volume expansion")
    window_highs, window_lows = highs[-60:], lows[-60:]
    swing_highs, swing_lows = _swing_points(candles[-60:])
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        hh = window_highs[swing_highs[-1]] > window_highs[swing_highs[-2]]
        hl = window_lows[swing_lows[-1]] > window_lows[swing_lows[-2]]
        lh = window_highs[swing_highs[-1]] < window_highs[swing_highs[-2]]
        ll = window_lows[swing_lows[-1]] < window_lows[swing_lows[-2]]
        if direction == "BUY" and hh and hl:
            score += 20
            score_breakdown["swing_structure"] = 20
            evidence.append("Swing structure shows higher highs and higher lows")
        elif direction == "SELL" and lh and ll:
            score += 20
            score_breakdown["swing_structure"] = 20
            evidence.append("Swing structure shows lower highs and lower lows")
        else:
            cautions.append("Swing structure does not fully confirm direction")
    prior_low, prior_high = min(lows[-10:-1]), max(highs[-10:-1])
    if lows[-1] < prior_low and closes[-1] > prior_low:
        evidence.append("Possible sell-side liquidity sweep and reclaim")
        if direction == "BUY":
            score += 10
            score_breakdown["liquidity_sweep"] = 10
    elif highs[-1] > prior_high and closes[-1] < prior_high:
        evidence.append("Possible buy-side liquidity sweep and rejection")
        if direction == "SELL":
            score += 10
            score_breakdown["liquidity_sweep"] = 10
    evidence.extend(_fvg_evidence(candles))
    directional_fvg = _directional_unfilled_fvg(candles, direction)
    if directional_fvg:
        evidence.append(directional_fvg)
        score += 10
        score_breakdown["directional_unfilled_fvg"] = 10
    ob = _order_block_candidate(candles, direction)
    if ob:
        evidence.append(ob)
        score += 5
        score_breakdown["order_block"] = 5
    score = min(score, 100)
    status = "ALERT_CANDIDATE" if direction != "NEUTRAL" and score >= min_score else "NO_SIGNAL"
    quality = "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW"
    if status == "NO_SIGNAL":
        cautions.append("Quality threshold not met; no trade signal")
    cautions.append("Probabilistic analysis, not a guarantee or execution instruction")
    return Analysis(
        symbol, direction, score, quality, evidence, cautions, status,
        candles.copy(), score_breakdown=score_breakdown,
    )
