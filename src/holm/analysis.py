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


def _swing_points(candles: list[dict], left: int = 2, right: int = 2) -> tuple[list[int], list[int]]:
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


def analyze_candles(symbol: str, candles: list[dict], min_score: int = 75) -> Analysis:
    """Conservative educational scoring; never invents entry, stop or target prices."""
    if len(candles) < 30:
        return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                        cautions=["At least 30 candles are required"])
    fields = ("open", "high", "low", "close", "volume")
    if any(any(k not in c or not isfinite(float(c[k])) for k in fields) for c in candles):
        return Analysis(symbol, "NEUTRAL", 0, "INVALID_DATA",
                        cautions=["Missing or non-finite candle values"])
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c["volume"]) for c in candles]
    fast, slow = mean(closes[-9:]), mean(closes[-21:])
    direction = "BUY" if fast > slow and closes[-1] > fast else (
        "SELL" if fast < slow and closes[-1] < fast else "NEUTRAL"
    )
    evidence, cautions, score = [], [], 0
    if direction != "NEUTRAL":
        score += 20
        evidence.append(f"Short-term mean alignment supports {direction}")
    recent_high, recent_low = max(highs[-20:-1]), min(lows[-20:-1])
    if direction == "BUY" and closes[-1] > recent_high:
        score += 20
        evidence.append("Close broke above prior 19-candle range")
    elif direction == "SELL" and closes[-1] < recent_low:
        score += 20
        evidence.append("Close broke below prior 19-candle range")
    else:
        cautions.append("No confirmed close beyond the recent range")
    avg_volume = mean(volumes[-21:-1])
    if avg_volume > 0 and volumes[-1] > avg_volume * 1.5:
        score += 15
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
            evidence.append("Swing structure shows higher highs and higher lows")
        elif direction == "SELL" and lh and ll:
            score += 20
            evidence.append("Swing structure shows lower highs and lower lows")
        else:
            cautions.append("Swing structure does not fully confirm direction")
    prior_low, prior_high = min(lows[-10:-1]), max(highs[-10:-1])
    if lows[-1] < prior_low and closes[-1] > prior_low:
        evidence.append("Possible sell-side liquidity sweep and reclaim")
        if direction == "BUY":
            score += 10
    elif highs[-1] > prior_high and closes[-1] < prior_high:
        evidence.append("Possible buy-side liquidity sweep and rejection")
        if direction == "SELL":
            score += 10
    score = min(score, 100)
    status = "ALERT_CANDIDATE" if direction != "NEUTRAL" and score >= min_score else "NO_SIGNAL"
    quality = "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW"
    if status == "NO_SIGNAL":
        cautions.append("Quality threshold not met; no trade signal")
    cautions.append("Probabilistic analysis, not a guarantee or execution instruction")
    return Analysis(symbol, direction, score, quality, evidence, cautions, status)
