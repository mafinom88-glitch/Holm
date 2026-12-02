"""Deterministic, candle-close-only research backtester.

All strategies share next-open entry, ATR risk, exit horizon, and cost model.
This is research code only and cannot place orders.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from statistics import mean

from holm.analysis import analyze_candles

Candle = dict[str, int | float]
SignalRule = Callable[[list[Candle]], int]


@dataclass(frozen=True)
class BacktestConfig:
    fee_bps_per_side: float = 5.0
    slippage_bps_per_side: float = 3.0
    stop_atr: float = 1.5
    reward_risk: float = 2.0
    max_holding_bars: int = 24
    risk_fraction: float = 0.01


@dataclass(frozen=True)
class Trade:
    direction: int
    signal_time: int
    entry_time: int
    exit_time: int
    entry: float
    exit: float
    gross_r: float
    net_r: float
    outcome: str
    funding_r: float


@dataclass(frozen=True)
class BacktestReport:
    strategy: str
    signals: int
    filled: int
    wins: int
    losses: int
    ambiguous: int
    unresolved: int
    win_rate: float | None
    expectancy_r: float | None
    profit_factor: float | None
    max_drawdown_r: float
    trades: tuple[Trade, ...]


def _valid(c: Candle) -> bool:
    try:
        values = [float(c[k]) for k in ("open", "high", "low", "close", "volume")]
    except (KeyError, TypeError, ValueError):
        return False
    opened, high, low, close, volume = values
    return (all(isfinite(v) for v in values) and low <= min(opened, close)
            and high >= max(opened, close) and high >= low and volume >= 0)


def _atr(history: list[Candle], period: int = 14) -> float | None:
    if len(history) < period + 1:
        return None
    ranges = []
    for previous, current in zip(history[-period-1:-1], history[-period:], strict=True):
        ranges.append(max(
            float(current["high"]) - float(current["low"]),
            abs(float(current["high"]) - float(previous["close"])),
            abs(float(current["low"]) - float(previous["close"])),
        ))
    value = mean(ranges)
    return value if isfinite(value) and value > 0 else None


def _mean_alignment(h: list[Candle]) -> int:
    closes = [float(c["close"]) for c in h]
    fast, slow = mean(closes[-9:]), mean(closes[-21:])
    return 1 if closes[-1] > fast > slow else -1 if closes[-1] < fast < slow else 0


def _trend_following(h: list[Candle]) -> int:
    closes = [float(c["close"]) for c in h]
    fast, slow = mean(closes[-20:]), mean(closes[-50:])
    return 1 if closes[-1] > fast > slow else -1 if closes[-1] < fast < slow else 0


def _breakout(h: list[Candle]) -> int:
    close = float(h[-1]["close"])
    upper = max(float(c["high"]) for c in h[-21:-1])
    lower = min(float(c["low"]) for c in h[-21:-1])
    return 1 if close > upper else -1 if close < lower else 0


def _volume_breakout(h: list[Candle]) -> int:
    direction = _breakout(h)
    baseline = mean(float(c["volume"]) for c in h[-21:-1])
    return direction if baseline > 0 and float(h[-1]["volume"]) >= 1.5 * baseline else 0


def _mean_reversion(h: list[Candle]) -> int:
    closes = [float(c["close"]) for c in h]
    center = mean(closes[-20:])
    deviation = (sum((x - center) ** 2 for x in closes[-20:]) / 20) ** 0.5
    if deviation <= 0:
        return 0
    z = (closes[-1] - center) / deviation
    # Range filter: reject directional 20/50 mean alignment.
    if _trend_following(h) != 0:
        return 0
    return -1 if z >= 2 else 1 if z <= -2 else 0


def _liquidity_sweep_reclaim(h: list[Candle]) -> int:
    """Standalone sweep/reclaim rule using only the last closed candle."""
    prior_low = min(float(c["low"]) for c in h[-11:-1])
    prior_high = max(float(c["high"]) for c in h[-11:-1])
    last = h[-1]
    swept_low = float(last["low"]) < prior_low and float(last["close"]) > prior_low
    swept_high = float(last["high"]) > prior_high and float(last["close"]) < prior_high
    if swept_low == swept_high:
        return 0
    return 1 if swept_low else -1


def _displacement_fvg(h: list[Candle]) -> int:
    """Three-candle FVG with a displacement-sized middle body."""
    if len(h) < 24:
        return 0
    first, impulse, third = h[-3:]
    prior_bodies = [
        abs(float(c["close"]) - float(c["open"])) for c in h[-23:-3]
    ]
    baseline = mean(prior_bodies)
    body = abs(float(impulse["close"]) - float(impulse["open"]))
    if baseline <= 0 or body < baseline * 1.5:
        return 0
    bullish = (
        float(impulse["close"]) > float(impulse["open"])
        and float(first["high"]) < float(third["low"])
    )
    bearish = (
        float(impulse["close"]) < float(impulse["open"])
        and float(first["low"]) > float(third["high"])
    )
    return 1 if bullish else -1 if bearish else 0


def _vwap_reclaim(h: list[Candle]) -> int:
    """Rolling 24-bar OHLCV VWAP cross; a candle-volume approximation."""
    if len(h) < 25:
        return 0

    def vwap(window: list[Candle]) -> float | None:
        total_volume = sum(float(c["volume"]) for c in window)
        if total_volume <= 0:
            return None
        weighted = sum(
            ((float(c["high"]) + float(c["low"]) + float(c["close"])) / 3)
            * float(c["volume"]) for c in window
        )
        return weighted / total_volume

    previous_vwap = vwap(h[-25:-1])
    current_vwap = vwap(h[-24:])
    if previous_vwap is None or current_vwap is None:
        return 0
    previous_close = float(h[-2]["close"])
    close = float(h[-1]["close"])
    if previous_close <= previous_vwap and close > current_vwap:
        return 1
    if previous_close >= previous_vwap and close < current_vwap:
        return -1
    return 0


def _volume_profile_approx(h: list[Candle]) -> int:
    """OHLCV typical-price histogram; explicitly not trade-level Volume Profile."""
    window = h[-50:]
    low = min(float(c["low"]) for c in window)
    high = max(float(c["high"]) for c in window)
    if high <= low:
        return 0
    bins = [0.0] * 24
    width = (high - low) / len(bins)
    for candle in window:
        typical = (
            float(candle["high"]) + float(candle["low"]) + float(candle["close"])
        ) / 3
        index = min(len(bins) - 1, int((typical - low) / width))
        bins[index] += float(candle["volume"])
    total = sum(bins)
    if total <= 0:
        return 0
    poc = max(range(len(bins)), key=bins.__getitem__)
    left = right = poc
    included = bins[poc]
    while included < total * 0.70 and (left > 0 or right < len(bins) - 1):
        left_volume = bins[left - 1] if left > 0 else -1
        right_volume = bins[right + 1] if right < len(bins) - 1 else -1
        if right_volume > left_volume:
            right += 1
            included += bins[right]
        else:
            left -= 1
            included += bins[left]
    value_low = low + left * width
    value_high = low + (right + 1) * width
    close = float(h[-1]["close"])
    return 1 if close > value_high else -1 if close < value_low else 0


def _holm_baseline(h: list[Candle]) -> int:
    """Use the actual production candle analyzer at this historical decision point."""
    result = analyze_candles("RESEARCH", h, min_score=75)
    if result.status != "ALERT_CANDIDATE":
        return 0
    return 1 if result.direction == "BUY" else -1 if result.direction == "SELL" else 0


STRATEGIES: dict[str, SignalRule] = {
    "holm_baseline": _holm_baseline,
    "trend_following": _trend_following,
    "breakout": _breakout,
    "breakout_volume": _volume_breakout,
    "mean_reversion_range": _mean_reversion,
    "liquidity_sweep_reclaim": _liquidity_sweep_reclaim,
    "displacement_fvg": _displacement_fvg,
    "vwap_reclaim_ohlcv": _vwap_reclaim,
    "volume_profile_ohlcv_approx": _volume_profile_approx,
}


def run_backtest(
    candles: list[Candle],
    strategy: str,
    *,
    config: BacktestConfig = BacktestConfig(),
    funding_rates: list[dict[str, int | float | str]] | None = None,
    start_index: int = 50,
    end_index: int | None = None,
) -> BacktestReport:
    """Run a chronological test; a signal at i can only enter at i+1 open."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy: {strategy}")
    if funding_rates is None:
        raise ValueError("funding history must be supplied explicitly; missing is not zero")
    if config.fee_bps_per_side < 0 or config.slippage_bps_per_side < 0:
        raise ValueError("fees and slippage cannot be negative")
    if config.stop_atr <= 0 or config.reward_risk <= 0 or config.max_holding_bars < 1:
        raise ValueError("invalid risk or holding configuration")
    if not 0 < config.risk_fraction <= 1:
        raise ValueError("risk_fraction must be in (0, 1]")
    if any(not _valid(c) for c in candles):
        raise ValueError("invalid OHLCV candle supplied to backtest")
    times = [int(c["timestamp"]) for c in candles]
    if times != sorted(set(times)):
        raise ValueError("candles must have unique, ascending timestamps")

    funding = sorted(
        ((int(item["funding_time"]), float(item["funding_rate"]))
         for item in (funding_rates or [])),
        key=lambda item: item[0],
    )
    if any(not isfinite(rate) for _, rate in funding):
        raise ValueError("funding rates must be finite")

    last_index = len(candles) - 1 if end_index is None else end_index
    if start_index < 50 or last_index >= len(candles) or last_index <= start_index:
        raise ValueError("invalid backtest evaluation window")
    rule = STRATEGIES[strategy]
    fee = config.fee_bps_per_side / 10_000
    slip = config.slippage_bps_per_side / 10_000
    trades: list[Trade] = []
    signals = ambiguous = unresolved = 0
    i = start_index
    while i < last_index:
        history = candles[:i + 1]
        direction = int(rule(history))
        if direction not in (-1, 0, 1):
            raise ValueError("strategy rules must return -1, 0, or 1")
        if direction == 0:
            i += 1
            continue
        signals += 1
        atr = _atr(history)
        if atr is None:
            i += 1
            continue
        entry_bar = candles[i + 1]
        raw_entry = float(entry_bar["open"])
        entry = raw_entry * (1 + slip * direction)
        risk = atr * config.stop_atr
        stop = entry - direction * risk
        target = entry + direction * risk * config.reward_risk
        trade_end_index = min(last_index, i + config.max_holding_bars)
        exit_index = None
        exit_price = None
        outcome = "unresolved"
        is_ambiguous = False
        for j in range(i + 1, trade_end_index + 1):
            bar = candles[j]
            hit_stop = (float(bar["low"]) <= stop if direction == 1
                        else float(bar["high"]) >= stop)
            hit_target = (float(bar["high"]) >= target if direction == 1
                          else float(bar["low"]) <= target)
            if hit_stop and hit_target:
                is_ambiguous = True
                break
            if hit_stop:
                exit_index, exit_price, outcome = j, stop, "loss"
                break
            if hit_target:
                exit_index, exit_price, outcome = j, target, "win"
                break
        if is_ambiguous:
            ambiguous += 1
            i = (j + 1)
            continue
        if exit_index is None:
            if trade_end_index == last_index:
                unresolved += 1
                break
            exit_index = trade_end_index
            exit_price = float(candles[trade_end_index]["close"])
            outcome = "time_exit"
        assert exit_price is not None
        executed_exit = exit_price * (1 - slip * direction)
        gross_r = direction * (executed_exit - entry) / risk
        funding_cost = sum(
            direction * rate * entry / risk
            for timestamp, rate in funding
            if int(entry_bar["timestamp"]) < timestamp <= int(candles[exit_index]["timestamp"])
        )
        fee_r = (fee * entry + fee * executed_exit) / risk
        net_r = gross_r - fee_r - funding_cost
        trades.append(Trade(
            direction=direction, signal_time=times[i], entry_time=times[i + 1],
            exit_time=times[exit_index], entry=entry, exit=executed_exit,
            gross_r=gross_r, net_r=net_r, outcome=outcome, funding_r=funding_cost,
        ))
        i = exit_index + 1

    wins = sum(t.net_r > 0 for t in trades)
    losses = sum(t.net_r <= 0 for t in trades)
    gains = sum(t.net_r for t in trades if t.net_r > 0)
    loss_abs = -sum(t.net_r for t in trades if t.net_r < 0)
    equity = peak = max_dd = 0.0
    for trade in trades:
        equity += trade.net_r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return BacktestReport(
        strategy=strategy, signals=signals, filled=len(trades), wins=wins,
        losses=losses, ambiguous=ambiguous, unresolved=unresolved,
        win_rate=(wins / len(trades) if trades else None),
        expectancy_r=(mean(t.net_r for t in trades) if trades else None),
        profit_factor=(gains / loss_abs if loss_abs else (float("inf") if gains else None)),
        max_drawdown_r=max_dd, trades=tuple(trades),
    )



def walk_forward_backtests(
    candles: list[Candle],
    strategy: str,
    windows: list[tuple[int, int]],
    *,
    config: BacktestConfig = BacktestConfig(),
    funding_rates: list[dict[str, int | float | str]] | None = None,
) -> list[BacktestReport]:
    """Evaluate fixed rules on chronological, non-overlapping OOS index windows.

    Each tuple is [start_index, end_index); preceding candles are indicator warm-up
    only and no signals before start_index can enter the evaluation report.
    """
    if not windows:
        raise ValueError("at least one out-of-sample window is required")
    reports = []
    previous_end = 50
    for start, end in windows:
        if start < 50 or end <= start or end > len(candles) or start < previous_end:
            raise ValueError("walk-forward windows must be valid and chronological")
        reports.append(run_backtest(
            candles, strategy, config=config, funding_rates=funding_rates,
            start_index=start, end_index=end - 1,
        ))
        previous_end = end
    return reports
