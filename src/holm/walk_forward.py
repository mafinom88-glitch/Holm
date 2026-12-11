from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from typing import Any

from holm.specialists import audit_specialists


def simulate_plan(
    plan: dict[str, Any], future: list[dict[str, Any]], direction: str, *,
    fee_bps: float = 5.0, slippage_bps: float = 2.0,
    max_wait_bars: int = 16, max_hold_bars: int = 96,
    funding_rates: Iterable[dict[str, Any]] = (),
) -> dict[str, Any] | None:
    """Require a closed retest confirmation, then fill next bar only inside the zone.

    If stop and target share an execution candle, stop wins conservatively.
    """
    if direction not in {"BUY", "SELL"} or len(future) < 2:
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

    side = 1.0 if direction == "BUY" else -1.0
    confirmation_offset = None
    entry_offset = None
    entry_bar = None
    for offset, candle in enumerate(future[:max_wait_bars]):
        candle_low = float(candle["low"])
        candle_high = float(candle["high"])
        if direction == "BUY" and candle_low <= stop:
            return None
        if direction == "SELL" and candle_high >= stop:
            return None
        touched = candle_low <= high and candle_high >= low
        close = float(candle["close"])
        opened = float(candle["open"])
        close_inside = low <= close <= high
        directional_close = close > opened if direction == "BUY" else close < opened
        if not (touched and close_inside and directional_close):
            continue

        next_offset = offset + 1
        if next_offset >= len(future):
            return None
        candidate_entry = future[next_offset]
        raw_entry = float(candidate_entry["open"])
        # Do not chase a confirmation if the next bar has already left the zone.
        if not low <= raw_entry <= high:
            continue
        confirmation_offset = offset
        entry_offset = next_offset
        entry_bar = candidate_entry
        break

    if entry_offset is None or entry_bar is None or confirmation_offset is None:
        return None

    raw_entry = float(entry_bar["open"])
    entry = raw_entry * (1 + slip * side)
    risk = abs(entry - stop)
    if risk <= 0 or not isfinite(risk):
        return None

    exit_bar = None
    exit_offset = entry_offset
    exit_reason = "TIME_EXIT"
    raw_exit = float(entry_bar["close"])
    same_candle_stop_target = False
    last_offset = min(len(future) - 1, entry_offset + max_hold_bars - 1)
    for offset in range(entry_offset, last_offset + 1):
        candle = future[offset]
        candle_low, candle_high = float(candle["low"]), float(candle["high"])
        stop_hit = candle_low <= stop if direction == "BUY" else candle_high >= stop
        target_hit = candle_high >= target if direction == "BUY" else candle_low <= target
        if stop_hit and target_hit:
            # OHLCV cannot reveal intrabar ordering; retain the conservative stop-first rule.
            same_candle_stop_target = True
        if stop_hit:
            raw_exit = (
                min(float(candle["open"]), stop) if direction == "BUY"
                else max(float(candle["open"]), stop)
            )
            exit_reason, exit_offset, exit_bar = "STOP_LOSS", offset, candle
            break
        if target_hit:
            raw_exit = target
            exit_reason, exit_offset, exit_bar = "TAKE_PROFIT", offset, candle
            break
        if offset == last_offset:
            raw_exit, exit_offset, exit_bar = float(candle["close"]), offset, candle

    exit_price = raw_exit * (1 - slip * side)
    gross_pnl = side * (exit_price - entry)
    fees = (abs(entry) + abs(exit_price)) * fee
    entry_time = int(entry_bar.get("timestamp", 0))
    exit_candle = exit_bar or entry_bar
    # Binance kline timestamps mark candle opens; funding settles during the
    # candle, so use its close timestamp when available.
    exit_time = int(exit_candle.get("close_time", exit_candle.get("timestamp", entry_time)))
    funding_pnl = 0.0
    for item in funding_rates:
        funding_time = int(item.get("fundingTime", 0))
        if entry_time < funding_time <= exit_time:
            rate = float(item.get("fundingRate", 0.0))
            if isfinite(rate):
                funding_pnl -= side * entry * rate
    net_pnl = gross_pnl - fees + funding_pnl
    return {
        "direction": direction, "entry_time": entry_time, "exit_time": exit_time,
        "entry_price": entry, "exit_price": exit_price, "stop_loss": stop,
        "take_profit": target, "exit_reason": exit_reason,
        "confirmation_offset": confirmation_offset,
        "confirmation_bars_after_signal": confirmation_offset + 1,
        "entry_bars_after_signal": entry_offset + 1,
        "same_candle_stop_target": same_candle_stop_target,
        "bars_held": exit_offset - entry_offset + 1, "gross_pnl": gross_pnl,
        "fees": fees, "funding_pnl": funding_pnl, "net_pnl": net_pnl,
        "net_r": net_pnl / risk, "exit_offset": exit_offset,
    }


def metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "wins": 0, "losses": 0, "win_rate_pct": None,
                "expectancy_r": None, "profit_factor": None, "total_net_r": 0.0,
                "max_drawdown_r": 0.0}
    returns = [float(item["net_r"]) for item in trades]
    wins, losses = [x for x in returns if x > 0], [x for x in returns if x <= 0]
    equity = peak = drawdown = 0.0
    for value in returns:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    loss_total = abs(sum(losses))
    return {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(trades), 2),
        "expectancy_r": round(sum(returns) / len(returns), 4),
        "profit_factor": round(sum(wins) / loss_total, 4) if loss_total else None,
        "total_net_r": round(sum(returns), 4), "max_drawdown_r": round(drawdown, 4),
    }


def walk_forward_symbol(
    symbol: str, timeframe: str, candles: list[dict[str, Any]], analyzer: Any,
    plan_builder: Any, funding_rates: list[dict[str, Any]], *,
    min_score: int = 75, fee_bps: float = 5.0, slippage_bps: float = 2.0,
    max_wait_bars: int = 16, max_hold_bars: int = 96,
) -> dict[str, Any]:
    """Chronological replay; analysis sees only closed candles through the signal bar."""
    split = int(len(candles) * 0.7)
    trades: list[dict[str, Any]] = []
    index = 80
    while index < len(candles) - 1:
        history = candles[max(0, index - 119): index + 1]
        analysis = analyzer(symbol, history, min_score=min_score)
        if analysis.status != "ALERT_CANDIDATE" or analysis.score < min_score:
            index += 1
            continue
        plan = plan_builder(analysis.direction, history, timeframe)
        if not plan:
            index += 1
            continue
        trade = simulate_plan(
            plan, candles[index + 1:], analysis.direction, fee_bps=fee_bps,
            slippage_bps=slippage_bps, max_wait_bars=max_wait_bars,
            max_hold_bars=max_hold_bars, funding_rates=funding_rates,
        )
        if trade is None:
            index += 1
            continue
        trade.update(symbol=symbol, timeframe=timeframe,
                     signal_time=int(candles[index].get("timestamp", 0)),
                     score=int(analysis.score),
                     score_breakdown=dict(getattr(analysis, "score_breakdown", {}) or {}),
                     evidence=list(getattr(analysis, "evidence", []) or []),
                     cautions=list(getattr(analysis, "cautions", []) or []),
                     specialist_diagnostics=audit_specialists(
                         history, direction=analysis.direction, plan=plan
                     ))
        trades.append(trade)
        # Skip forward past the exit candle; do not overlap positions on one symbol.
        index += 2 + int(trade["exit_offset"])
    split_time = int(candles[split].get("timestamp", 0)) if split < len(candles) else None
    oos = [
        item for item in trades
        if split_time is not None and int(item["signal_time"]) >= split_time
    ]
    return {
        "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
        "split_index": split, "split_timestamp": split_time,
        "all_periods": metrics(trades), "out_of_sample": metrics(oos), "trades": trades,
    }
