from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from typing import Any


def simulate_plan(
    plan: dict[str, Any],
    future: list[dict[str, Any]],
    direction: str,
    *,
    fee_bps: float = 5.0,
    slippage_bps: float = 2.0,
    max_wait_bars: int = 16,
    max_hold_bars: int = 96,
    funding_rates: Iterable[dict[str, Any]] = (),
) -> dict[str, Any] | None:
    """Conservative next-bar execution simulation; returns None when entry never fills."""
    if direction not in {"BUY", "SELL"} or not future:
        return None
    fee = max(0.0, float(fee_bps)) / 10_000
    slip = max(0.0, float(slippage_bps)) / 10_000
    low, high = float(plan["entry_low"]), float(plan["entry_high"])
    stop, target = float(plan["stop_loss"]), float(plan["take_profit"])
    if not all(isfinite(x) for x in (low, high, stop, target)) or low >= high:
        return None
    if direction == "BUY" and not stop < low < high < target:
        return None
    if direction == "SELL" and not target < low < high < stop:
        return None

    entry_offset = None
    for offset, candle in enumerate(future[:max_wait_bars]):
        if float(candle["low"]) <= high and float(candle["high"]) >= low:
            entry_offset = offset
            break
        # If price has already crossed the invalidation level before entry, discard.
        if direction == "BUY" and float(candle["low"]) <= stop:
            return None
        if direction == "SELL" and float(candle["high"]) >= stop:
            return None
    if entry_offset is None:
        return None

    entry_bar = future[entry_offset]
    side = 1.0 if direction == "BUY" else -1.0
    raw_entry = high if direction == "BUY" else low
    entry = raw_entry * (1 + slip * side)
    risk = abs(raw_entry - stop)
    if risk <= 0:
        return None

    exit_bar = None
    exit_index = entry_offset
    exit_reason = "TIME_EXIT"
    raw_exit = float(entry_bar["close"])
    last_offset = min(len(future) - 1, entry_offset + max_hold_bars - 1)
    for offset in range(entry_offset, last_offset + 1):
        candle = future[offset]
        candle_low, candle_high = float(candle["low"]), float(candle["high"])
        stop_hit = candle_low <= stop if direction == "BUY" else candle_high >= stop
        target_hit = candle_high >= target if direction == "BUY" else candle_low <= target
        if stop_hit:
            # If both barriers are inside one OHLC candle, stop is assumed first.
            raw_exit = min(float(candle["open"]), stop) if direction == "BUY" else max(float(candle["open"]), stop)
            exit_reason = "STOP_LOSS"
            exit_index = offset
            exit_bar = candle
            break
        if target_hit:
            raw_exit = target
            exit_reason = "TAKE_PROFIT"
            exit_index = offset
            exit_bar = candle
            break
        if offset == last_offset:
            raw_exit = float(candle["close"])
            exit_index = offset
            exit_bar = candle

    exit_price = raw_exit * (1 - slip * side)
    gross_pnl = side * (exit_price - entry)
    fees = (abs(entry) + abs(exit_price)) * fee
    funding_pnl = 0.0
    entry_time = int(entry_bar.get("timestamp", 0))
    exit_time = int((exit_bar or entry_bar).get("timestamp", entry_time))
    for item in funding_rates:
        funding_time = int(item.get("fundingTime", 0))
        if entry_time <= funding_time <= exit_time:
            rate = float(item.get("fundingRate", 0.0))
            if isfinite(rate):
                funding_pnl -= side * entry * rate
    net_pnl = gross_pnl - fees + funding_pnl
    return {
        "direction": direction,
        "entry_time": entry_time,
        "exit_time": exit_time,
        "entry_price": entry,
        "exit_price": exit_price,
        "stop_loss": stop,
        "take_profit": target,
        "exit_reason": exit_reason,
        "bars_held": exit_index - entry_offset + 1,
        "gross_pnl": gross_pnl,
        "fees": fees,
        "funding_pnl": funding_pnl,
        "net_pnl": net_pnl,
        "net_r": net_pnl / risk,
        "exit_offset": exit_index,
    }


def metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "trades": 0, "wins": 0, "losses": 0, "win_rate_pct": None,
            "expectancy_r": None, "profit_factor": None, "total_net_r": 0.0,
            "max_drawdown_r": 0.0,
        }
    returns = [float(item["net_r"]) for item in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value <= 0]
    equity = peak = 0.0
    drawdown = 0.0
    for value in returns:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    loss_total = abs(sum(losses))
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(trades), 2),
        "expectancy_r": round(sum(returns) / len(returns), 4),
        "profit_factor": round(sum(wins) / loss_total, 4) if loss_total else None,
        "total_net_r": round(sum(returns), 4),
        "max_drawdown_r": round(drawdown, 4),
    }


def walk_forward_symbol(
    symbol: str,
    timeframe: str,
    candles: list[dict[str, Any]],
    analyzer: Any,
    plan_builder: Any,
    funding_rates: list[dict[str, Any]],
    *,
    min_score: int = 75,
    fee_bps: float = 5.0,
    slippage_bps: float = 2.0,
    max_wait_bars: int = 16,
    max_hold_bars: int = 96,
) -> dict[str, Any]:
    """Replay closed bars in order; every decision sees only candles up to that close."""
    split = int(len(candles) * 0.7)
    trades: list[dict[str, Any]] = []
    index = 80
    while index < split - 1:
        history = candles[max(0, index - 119): index + 1]
        analysis = analyzer(symbol, history, min_score=min_score)
        if analysis.status != "ALERT_CANDIDATE" or analysis.score < min_score:
            index += 1
            continue
        plan = plan_builder(analysis.direction, history, timeframe)
        if not plan:
            index += 1
            continue
        future = candles[index + 1:]
        trade = simulate_plan(
            plan, future, analysis.direction, fee_bps=fee_bps,
            slippage_bps=slippage_bps, max_wait_bars=max_wait_bars,
            max_hold_bars=max_hold_bars, funding_rates=funding_rates,
        )
        if trade is None:
            index += 1
            continue
        trade["symbol"] = symbol
        trade["timeframe"] = timeframe
        trade["signal_time"] = int(candles[index].get("timestamp", 0))
        trade["score"] = int(analysis.score)
        trades.append(trade)
        index += 1 + int(trade["exit_offset"])
    oos = [item for item in trades if int(item["entry_time"]) >= int(candles[split].get("timestamp", 0))] if split < len(candles) else []
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "candles": len(candles),
        "split_index": split,
        "split_timestamp": int(candles[split].get("timestamp", 0)) if split < len(candles) else None,
        "all_periods": metrics(trades),
        "out_of_sample": metrics(oos),
        "trades": trades,
    }
