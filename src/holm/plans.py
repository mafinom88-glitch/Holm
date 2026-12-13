from __future__ import annotations

from statistics import mean

from holm.analysis import _swing_points


def _atr(candles: list[dict], period: int = 14) -> float:
    true_ranges = []
    for index in range(1, len(candles)):
        candle = candles[index]
        previous_close = float(candles[index - 1]["close"])
        true_ranges.append(max(
            float(candle["high"]) - float(candle["low"]),
            abs(float(candle["high"]) - previous_close),
            abs(float(candle["low"]) - previous_close),
        ))
    return mean(true_ranges[-period:]) if true_ranges else 0.0


def _recent_fvgs(candles: list[dict], direction: str) -> list[tuple[int, float, float]]:
    candidates = []
    start = max(0, len(candles) - 40)
    for index in range(start, len(candles) - 2):
        first, third = candles[index], candles[index + 2]
        if direction == "BUY" and float(first["high"]) < float(third["low"]):
            lower, upper = float(first["high"]), float(third["low"])
            fully_filled = any(float(item["low"]) <= lower for item in candles[index + 3:])
        elif direction == "SELL" and float(first["low"]) > float(third["high"]):
            lower, upper = float(third["high"]), float(first["low"])
            fully_filled = any(float(item["high"]) >= upper for item in candles[index + 3:])
        else:
            continue
        if not fully_filled:
            candidates.append((index, lower, upper))
    return candidates


def build_trade_plan(
    direction: str, candles: list[dict], timeframe: str = "1h",
    diagnostics: dict[str, str] | None = None,
) -> dict | None:
    """Build a conditional FVG retest plan; optionally record a non-invasive rejection reason."""
    def reject(reason: str) -> None:
        if diagnostics is not None:
            diagnostics["reason"] = reason
        return None

    if direction not in {"BUY", "SELL"}:
        return reject("invalid_direction")
    if len(candles) < 40:
        return reject("insufficient_candles")
    atr = _atr(candles)
    if atr <= 0:
        return reject("non_positive_atr")
    current = float(candles[-1]["close"])
    fvgs = _recent_fvgs(candles, direction)
    if not fvgs:
        return reject("no_unfilled_directional_fvg")

    selected = None
    for _, lower, upper in reversed(fvgs):
        midpoint = (lower + upper) / 2
        if direction == "BUY" and current >= lower and current - upper <= atr * 2:
            selected = (lower, upper, midpoint)
            break
        if direction == "SELL" and current <= upper and lower - current <= atr * 2:
            selected = (lower, upper, midpoint)
            break
    if selected is None:
        return reject("no_fvg_within_2atr")

    entry_low, entry_high, _ = selected
    window = candles[-80:]
    swing_highs, swing_lows = _swing_points(window)
    high_levels = [float(window[i]["high"]) for i in swing_highs]
    low_levels = [float(window[i]["low"]) for i in swing_lows]

    if direction == "BUY":
        structural_stops = [level for level in low_levels if level < entry_low]
        stop = max(structural_stops) if structural_stops else entry_low - atr * 0.5
        # Calculate risk/reward from the least favorable edge of the entry zone.
        entry_reference = entry_high
        if entry_reference <= stop:
            return reject("invalid_stop_geometry")
        risk = entry_reference - stop
        targets = sorted(level for level in high_levels if level > current)
        target = next((level for level in targets if (level - entry_reference) / risk >= 1.5), None)
        target_source = "next confirmed swing-high liquidity"
        if target is None:
            target = entry_reference + risk * 2.0
            target_source = "2R measured projection; no confirmed external swing target"
        condition = "Wait for a retest of the bullish FVG and a bullish close from the zone"
        invalidation = f"{timeframe} close below {entry_low:g} invalidates this setup"
    else:
        structural_stops = [level for level in high_levels if level > entry_high]
        stop = min(structural_stops) if structural_stops else entry_high + atr * 0.5
        # Calculate risk/reward from the least favorable edge of the entry zone.
        entry_reference = entry_low
        if stop <= entry_reference:
            return reject("invalid_stop_geometry")
        risk = stop - entry_reference
        targets = sorted(
            (level for level in low_levels if level < current), reverse=True
        )
        target = next((level for level in targets if (entry_reference - level) / risk >= 1.5), None)
        target_source = "next confirmed swing-low liquidity"
        if target is None:
            target = entry_reference - risk * 2.0
            target_source = "2R measured projection; no confirmed external swing target"
        condition = "Wait for a retest of the bearish FVG and a bearish close from the zone"
        invalidation = f"{timeframe} close above {entry_high:g} invalidates this setup"

    reward = target - entry_reference if direction == "BUY" else entry_reference - target
    risk_reward = reward / risk if risk else 0.0
    if risk_reward < 1.5:
        return reject("risk_reward_below_1_5")
    return {
        "direction": direction,
        "entry_low": entry_low,
        "entry_high": entry_high,
        "fvg_low": entry_low,
        "fvg_high": entry_high,
        "stop_loss": stop,
        "take_profit": target,
        "risk_reward": round(risk_reward, 2),
        "target_source": target_source,
        "entry_condition": condition,
        "invalidation": invalidation,
        "basis": f"{timeframe} unfilled FVG with independent timeframe confirmation",
    }
