from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from statistics import mean
from typing import Any


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float:
    ranges = []
    for index in range(1, len(candles)):
        item = candles[index]
        previous = float(candles[index - 1]["close"])
        ranges.append(max(
            float(item["high"]) - float(item["low"]),
            abs(float(item["high"]) - previous),
            abs(float(item["low"]) - previous),
        ))
    return mean(ranges[-period:]) if ranges else 0.0


def detect_sweep_reclaim(
    candles: list[dict[str, Any]], *, lookback: int = 20,
) -> dict[str, Any] | None:
    """Detect a closed-candle liquidity sweep and reclaim using past data only."""
    if len(candles) < max(lookback + 1, 30):
        return None
    current = candles[-1]
    prior = candles[-(lookback + 1):-1]
    try:
        high = float(current["high"])
        low = float(current["low"])
        opened = float(current["open"])
        close = float(current["close"])
        prior_high = max(float(item["high"]) for item in prior)
        prior_low = min(float(item["low"]) for item in prior)
        volume = float(current["volume"])
        average_volume = mean(float(item["volume"]) for item in prior)
        atr = _atr(candles)
    except (KeyError, TypeError, ValueError):
        return None
    if not all(isfinite(value) for value in (
        high, low, opened, close, prior_high, prior_low, volume, atr
    )) or atr <= 0 or high <= low:
        return None

    body = abs(close - opened)
    candle_range = high - low
    close_location = (close - low) / candle_range
    bullish = low < prior_low and close > prior_low and close > opened
    bearish = high > prior_high and close < prior_high and close < opened
    # Require a decisive reclaim near the candle extreme; do not use future bars.
    if bullish and close_location >= 0.65:
        direction = "BUY"
        sweep_level = prior_low
        sweep_extreme = low
    elif bearish and close_location <= 0.35:
        direction = "SELL"
        sweep_level = prior_high
        sweep_extreme = high
    else:
        return None

    # A tiny wick-through is not a meaningful liquidity run.
    sweep_depth = (
        (sweep_level - sweep_extreme) if direction == "BUY"
        else (sweep_extreme - sweep_level)
    )
    if sweep_depth < atr * 0.03 or body < candle_range * 0.35:
        return None
    volume_expansion = average_volume > 0 and volume >= average_volume * 1.2
    return {
        "direction": direction,
        "sweep_level": sweep_level,
        "sweep_extreme": sweep_extreme,
        "atr": atr,
        "score": 85 if volume_expansion else 75,
        "volume_expansion": volume_expansion,
        "close_location": close_location,
    }


def simulate_immediate_entry(
    signal: dict[str, Any], future: list[dict[str, Any]], *,
    fee_bps: float = 5.0, slippage_bps: float = 2.0,
    max_hold_bars: int = 24,
    funding_rates: Iterable[dict[str, Any]] = (),
) -> dict[str, Any] | None:
    """Enter at the next candle open; no post-alert retest or chase condition."""
    if not future or signal.get("direction") not in {"BUY", "SELL"}:
        return None
    direction = signal["direction"]
    side = 1.0 if direction == "BUY" else -1.0
    fee = max(0.0, float(fee_bps)) / 10_000
    slip = max(0.0, float(slippage_bps)) / 10_000
    raw_entry = float(future[0]["open"])
    entry = raw_entry * (1 + slip * side)
    atr = float(signal["atr"])
    extreme = float(signal["sweep_extreme"])
    stop = extreme - atr * 0.15 if direction == "BUY" else extreme + atr * 0.15
    risk = abs(entry - stop)
    if not all(isfinite(x) for x in (entry, stop, risk)) or risk <= 0:
        return None
    target = entry + side * risk * 2.0
    exit_reason = "TIME_EXIT"
    exit_offset = min(len(future), max_hold_bars) - 1
    raw_exit = float(future[exit_offset]["close"])
    same_candle_stop_target = False
    for offset, candle in enumerate(future[:max_hold_bars]):
        opened = float(candle["open"])
        low, high = float(candle["low"]), float(candle["high"])
        stop_hit = low <= stop if direction == "BUY" else high >= stop
        target_hit = high >= target if direction == "BUY" else low <= target
        if stop_hit and target_hit:
            same_candle_stop_target = True
        if stop_hit:
            raw_exit = min(opened, stop) if direction == "BUY" else max(opened, stop)
            exit_reason, exit_offset = "STOP_LOSS", offset
            break
        if target_hit:
            raw_exit = max(opened, target) if direction == "BUY" else min(opened, target)
            exit_reason, exit_offset = "TAKE_PROFIT", offset
            break
        if offset == min(len(future), max_hold_bars) - 1:
            raw_exit, exit_offset = float(candle["close"]), offset

    exit_price = raw_exit * (1 - slip * side)
    gross_pnl = side * (exit_price - entry)
    fees = (abs(entry) + abs(exit_price)) * fee
    entry_time = int(future[0].get("timestamp", 0))
    exit_bar = future[exit_offset]
    exit_time = int(exit_bar.get("close_time", exit_bar.get("timestamp", entry_time)))
    funding_pnl = 0.0
    for item in funding_rates:
        if entry_time < int(item.get("fundingTime", 0)) <= exit_time:
            rate = float(item.get("fundingRate", 0.0))
            if isfinite(rate):
                funding_pnl -= side * entry * rate
    net_pnl = gross_pnl - fees + funding_pnl
    return {
        "direction": direction, "entry_time": entry_time, "exit_time": exit_time,
        "entry_price": entry, "exit_price": exit_price, "stop_loss": stop,
        "take_profit": target, "exit_reason": exit_reason,
        "bars_held": exit_offset + 1, "gross_pnl": gross_pnl, "fees": fees,
        "funding_pnl": funding_pnl, "net_pnl": net_pnl, "net_r": net_pnl / risk,
        "same_candle_stop_target": same_candle_stop_target,
    }


def metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": None,
                "expectancy_r": None, "profit_factor": None, "total_net_r": 0.0,
                "max_drawdown_r": 0.0}
    values = [float(item["net_r"]) for item in trades]
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value <= 0]
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    loss_total = abs(sum(losses))
    return {
        "trades": len(values), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(values), 2),
        "expectancy_r": round(sum(values) / len(values), 4),
        "profit_factor": round(sum(wins) / loss_total, 4) if loss_total else None,
        "total_net_r": round(sum(values), 4), "max_drawdown_r": round(drawdown, 4),
    }


def replay_symbol(
    symbol: str, timeframe: str, candles: list[dict[str, Any]],
    funding_rates: list[dict[str, Any]], *, fee_bps: float = 5.0,
    slippage_bps: float = 2.0, max_hold_bars: int = 24,
) -> dict[str, Any]:
    split = int(len(candles) * 0.7)
    trades = []
    index = 30
    while index < len(candles) - 1:
        signal = detect_sweep_reclaim(candles[max(0, index - 60):index + 1])
        if signal is None:
            index += 1
            continue
        trade = simulate_immediate_entry(
            signal, candles[index + 1:], fee_bps=fee_bps,
            slippage_bps=slippage_bps, max_hold_bars=max_hold_bars,
            funding_rates=funding_rates,
        )
        if trade is None:
            index += 1
            continue
        trade.update(
            symbol=symbol, timeframe=timeframe,
            signal_time=int(candles[index].get("timestamp", 0)),
            score=signal["score"], sweep_level=signal["sweep_level"],
            sweep_extreme=signal["sweep_extreme"],
        )
        trades.append(trade)
        index += 2 + int(trade["bars_held"] - 1)

    split_time = int(candles[split]["timestamp"]) if split < len(candles) else None
    in_sample = [
        item for item in trades
        if split_time is not None and item["signal_time"] < split_time
        and item["exit_time"] < split_time
    ]
    out_of_sample = [
        item for item in trades
        if split_time is not None and item["signal_time"] >= split_time
    ]
    return {
        "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
        "split_timestamp": split_time, "trades": trades,
        "in_sample": metrics(sorted(in_sample, key=lambda x: x["entry_time"])),
        "out_of_sample": metrics(sorted(out_of_sample, key=lambda x: x["entry_time"])),
    }
