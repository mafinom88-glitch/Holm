from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite, sqrt
from typing import Any

from holm.analysis import analyze_candles
from holm.hybrid import evaluate_hybrid
from holm.plans import build_trade_plan

TIMEFRAME_MS = {
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


@dataclass(frozen=True)
class SimulatedTrade:
    variant: str
    symbol: str
    timeframe: str
    signal_timestamp_ms: int
    regime: str
    scanner: str
    outcome: str
    net_r: float | None
    net_bps: float | None
    bars_held: int
    false_positive: bool
    strategy_ids: tuple[str, ...] = ()
    quality_score: int | None = None
    readiness_score: int | None = None
    plan_risk_reward: float | None = None



@dataclass(frozen=True)
class VariantSignal:
    variant: str
    symbol: str
    timeframe: str
    direction: str
    quality_score: int
    regime: str
    conflict: bool
    readiness_score: int
    near_ready_score: int
    missing_conditions: tuple[str, ...]
    ready: bool
    near_ready: bool
    plan: dict[str, Any] | None
    strategy_ids: tuple[str, ...] = ()
    decision_reason: str | None = None


def _historical_readiness(
    candles: list[dict[str, Any]], direction: str,
    plan: dict[str, Any] | None, live_price: float,
) -> tuple[int, int, tuple[str, ...]]:
    """Keep production readiness intact and calculate NEAR_READY separately."""
    if not plan or not _valid_plan(plan, direction):
        return 0, 0, ("valid_plan_missing",)
    readiness = 10
    if len(candles) < 2:
        return readiness, 0, ("closed_confirmation_candle_unavailable",)
    readiness += 15
    if not isfinite(live_price) or live_price <= 0:
        return readiness, 0, ("live_price_unavailable",)
    readiness += 10

    last = candles[-1]
    low, high = float(plan["entry_low"]), float(plan["entry_high"])
    touched = float(last["low"]) <= high and float(last["high"]) >= low
    close_inside = low <= float(last["close"]) <= high
    directional = (
        float(last["close"]) > float(last["open"])
        if direction == "BUY"
        else float(last["close"]) < float(last["open"])
    )
    price_inside = low <= live_price <= high
    readiness += 15 if touched else 0
    readiness += 15 if close_inside else 0
    readiness += 15 if directional else 0
    readiness += 20 if price_inside else 0

    conditions = (
        ("entry_zone_not_touched", touched),
        ("close_not_inside_entry_zone", close_inside),
        ("directional_candle_not_confirmed", directional),
        ("live_price_outside_entry_zone", price_inside),
    )
    missing = tuple(name for name, passed in conditions if not passed)

    stop, target = float(plan["stop_loss"]), float(plan["take_profit"])
    if direction == "BUY":
        valid_geometry = stop < live_price < target
    elif direction == "SELL":
        valid_geometry = target < live_price < stop
    else:
        valid_geometry = False
    risk = abs(live_price - stop)
    reward = abs(target - live_price)
    risk_reward = reward / risk if risk > 0 else 0.0
    hard_near_ready_gates = (
        price_inside and valid_geometry and risk_reward >= 1.5
    )
    soft_missing = sum(not passed for _, passed in conditions[:3])
    near_score = (
        100 - 5 * soft_missing
        if hard_near_ready_gates and soft_missing <= 2
        else 0
    )
    return readiness, near_score, missing


def build_abcs_signals(
    symbol: str,
    timeframe: str,
    candles: list[dict[str, Any]],
    *,
    min_quality_score: int = 75,
    live_price: float | None = None,
    context_candles: dict[str, list[dict[str, Any]]] | None = None,
    order_flow: dict[str, dict[str, float | int | bool]] | None = None,
    quote_volume_usdt: float | None = None,
    scanner_role: str = "discovery",
    enabled_families: set[str] | None = None,
    enabled_strategies: set[str] | None = None,
    precomputed_evidence: tuple[list[Any], list[str], str] | None = None,
    include_baseline: bool = True,
) -> dict[str, VariantSignal]:
    """Create candidates from one closed-candle snapshot.

    Isolated hybrid ablations can skip the unrelated baseline analysis to avoid
    repeating its CPU-heavy candle scan for every family/strategy variant.
    """
    baseline = (
        analyze_candles(symbol, candles, min_quality_score)
        if include_baseline else None
    )
    hybrid = evaluate_hybrid(
        context_candles or {timeframe: candles},
        order_flow=order_flow,
        quote_volume_usdt=quote_volume_usdt,
        scanner_role=scanner_role,
        enabled_families=enabled_families,
        enabled_strategies=enabled_strategies,
        precomputed_evidence=precomputed_evidence,
    )
    price = float(live_price if live_price is not None else candles[-1]["close"])
    evidence_ids = tuple(sorted({item.strategy for item in hybrid.evidence}))
    candidates = []
    if baseline is not None:
        candidates.append((
            "A", baseline.direction, baseline.score,
            baseline.status == "ALERT_CANDIDATE", False,
        ))
    candidates.extend((
        ("B", hybrid.fixed_direction, hybrid.fixed_quality_score, True, hybrid.conflict),
        ("C", hybrid.direction, hybrid.adaptive_quality_score, True, hybrid.conflict),
    ))
    output: dict[str, VariantSignal] = {}
    for variant, direction, score, eligible, conflict in candidates:
        plan = None
        decision_reason = None
        if not eligible:
            decision_reason = "candidate_not_eligible"
        elif score < min_quality_score:
            decision_reason = "quality_below_minimum"
        elif direction not in {"BUY", "SELL"}:
            decision_reason = "invalid_direction"
        elif conflict:
            decision_reason = "strategy_conflict"
        else:
            plan = build_trade_plan(direction, candles, timeframe)
            if plan is None:
                decision_reason = "trade_plan_unavailable"
            elif float(plan.get("risk_reward", 0.0)) < 1.5:
                plan = None
                decision_reason = "risk_reward_below_minimum"
        readiness, near_score, missing = _historical_readiness(
            candles, direction, plan, price
        ) if plan else (0, 0, ())
        output[variant] = VariantSignal(
            variant=variant,
            symbol=symbol,
            timeframe=timeframe,
            direction=direction,
            quality_score=int(score),
            regime=hybrid.regime,
            conflict=conflict,
            readiness_score=readiness,
            near_ready_score=near_score,
            missing_conditions=missing,
            ready=bool(plan and readiness == 100),
            near_ready=bool(plan and 90 <= near_score < 100),
            plan=plan,
            strategy_ids=() if variant == "A" else evidence_ids,
            decision_reason=decision_reason,
        )
    return output


def _valid_plan(plan: dict[str, Any], direction: str) -> bool:
    try:
        entry_low = float(plan["entry_low"])
        entry_high = float(plan["entry_high"])
        stop = float(plan["stop_loss"])
        target = float(plan["take_profit"])
        values = (entry_low, entry_high, stop, target)
        if not all(isfinite(value) and value > 0 for value in values):
            return False
        if entry_low > entry_high:
            return False
        if direction == "BUY":
            return stop < entry_low <= entry_high < target
        if direction == "SELL":
            return target < entry_low <= entry_high < stop
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return False


def simulate_trade_path(
    candles: list[dict[str, Any]],
    *,
    variant: str,
    symbol: str,
    timeframe: str,
    signal_candle_open_ms: int,
    direction: str,
    plan: dict[str, Any],
    regime: str = "unknown",
    scanner: str = "unknown",
    strategy_ids: tuple[str, ...] = (),
    quality_score: int | None = None,
    readiness_score: int | None = None,
    plan_risk_reward: float | None = None,
    fee_bps_per_side: float = 5.0,
    slippage_bps_per_side: float = 3.0,
    max_bars: int = 500,
) -> SimulatedTrade:
    """Conservative OHLC replay. Entry/exit ambiguity is charged as an adverse stop."""
    if timeframe not in TIMEFRAME_MS or direction not in {"BUY", "SELL"}:
        raise ValueError("Unsupported timeframe or direction")
    if not _valid_plan(plan, direction):
        raise ValueError("Invalid entry/stop/target geometry")
    if (
        not isfinite(fee_bps_per_side) or fee_bps_per_side < 0
        or not isfinite(slippage_bps_per_side) or slippage_bps_per_side < 0
    ):
        raise ValueError("Fees and slippage must be finite non-negative bps")

    first_eligible_open = signal_candle_open_ms + TIMEFRAME_MS[timeframe]
    bars = sorted(
        (
            row for row in candles
            if int(row.get("timestamp", -1)) >= first_eligible_open
        ),
        key=lambda row: int(row["timestamp"]),
    )[:max(1, int(max_bars))]
    base = {
        "variant": variant,
        "symbol": symbol,
        "timeframe": timeframe,
        "signal_timestamp_ms": signal_candle_open_ms,
        "regime": regime,
        "scanner": scanner,
        "strategy_ids": strategy_ids,
        "quality_score": quality_score,
        "readiness_score": readiness_score,
        "plan_risk_reward": plan_risk_reward,
    }
    if not bars:
        return SimulatedTrade(**base, outcome="NO_DATA", net_r=None, net_bps=None,
                              bars_held=0, false_positive=False)

    low, high = float(plan["entry_low"]), float(plan["entry_high"])
    stop, target = float(plan["stop_loss"]), float(plan["take_profit"])
    slip = slippage_bps_per_side / 10_000
    fee_cost_bps = fee_bps_per_side * 2
    entry: float | None = None
    entry_index: int | None = None

    def calculate(exit_price: float, outcome: str, bars_held: int) -> SimulatedTrade:
        assert entry is not None
        if direction == "BUY":
            net_entry = entry * (1 + slip)
            net_exit = exit_price * (1 - slip)
            gross_bps = (net_exit / net_entry - 1) * 10_000
            risk_bps = abs(net_entry - stop) / net_entry * 10_000
        else:
            net_entry = entry * (1 - slip)
            net_exit = exit_price * (1 + slip)
            gross_bps = (net_entry / net_exit - 1) * 10_000
            risk_bps = abs(stop - net_entry) / net_entry * 10_000
        net_bps = gross_bps - fee_cost_bps
        net_r = net_bps / risk_bps if risk_bps > 0 else None
        false_positive = outcome in {"LOSS", "AMBIGUOUS"} or (
            outcome == "NO_EXIT" and net_r is not None and net_r <= 0
        )
        return SimulatedTrade(
            **base,
            outcome=outcome,
            net_r=round(net_r, 5) if net_r is not None else None,
            net_bps=round(net_bps, 3),
            bars_held=bars_held,
            false_positive=false_positive,
        )

    for index, candle in enumerate(bars):
        candle_high, candle_low = float(candle["high"]), float(candle["low"])
        if entry is None:
            if candle_high < low or candle_low > high:
                continue
            candle_open = float(candle["open"])
            if not isfinite(candle_open) or candle_open <= 0:
                raise ValueError("Entry candle open must be a finite positive price")
            # Fill at the first observable price in the zone: use the actual open
            # when it is already inside; otherwise use the first boundary crossed.
            # A READY historical signal specifically uses the next candle open,
            # so this keeps the replay fill consistent with its readiness check.
            entry = min(max(candle_open, low), high)
            entry_index = index
            stop_hit = candle_low <= stop if direction == "BUY" else candle_high >= stop
            target_hit = candle_high >= target if direction == "BUY" else candle_low <= target
            if stop_hit and target_hit:
                return calculate(stop, "AMBIGUOUS", 1)
            if stop_hit:
                return calculate(stop, "LOSS", 1)
            if target_hit:
                return calculate(target, "WIN", 1)
            continue

        stop_hit = candle_low <= stop if direction == "BUY" else candle_high >= stop
        target_hit = candle_high >= target if direction == "BUY" else candle_low <= target
        held = index - int(entry_index) + 1
        if stop_hit and target_hit:
            return calculate(stop, "AMBIGUOUS", held)
        if stop_hit:
            return calculate(stop, "LOSS", held)
        if target_hit:
            return calculate(target, "WIN", held)

    if entry is None:
        return SimulatedTrade(**base, outcome="NO_ENTRY", net_r=None, net_bps=None,
                              bars_held=len(bars), false_positive=False)
    last_close = float(bars[-1]["close"])
    return calculate(last_close, "NO_EXIT", len(bars) - int(entry_index))


def _wilson_interval(wins: int, sample_size: int, z: float = 1.96) -> tuple[float, float] | None:
    if sample_size <= 0:
        return None
    proportion = wins / sample_size
    denominator = 1 + z * z / sample_size
    center = (proportion + z * z / (2 * sample_size)) / denominator
    margin = (
        z * sqrt(
            proportion * (1 - proportion) / sample_size
            + z * z / (4 * sample_size * sample_size)
        ) / denominator
    )
    return round(max(0.0, center - margin) * 100, 2), round(
        min(1.0, center + margin) * 100, 2
    )


def summarize_trades(
    trades: list[SimulatedTrade], *, risk_per_trade_pct: float | None = None
) -> dict[str, Any]:
    """Return net-of-cost metrics; no-entry and missing-data cases stay separate."""
    decisive = [
        trade for trade in trades
        if trade.outcome in {"WIN", "LOSS", "AMBIGUOUS"} and trade.net_r is not None
    ]
    wins = [trade for trade in decisive if trade.outcome == "WIN"]
    positive = sum(max(0.0, float(trade.net_r)) for trade in decisive)
    negative = sum(min(0.0, float(trade.net_r)) for trade in decisive)
    net_returns = [float(trade.net_r) for trade in decisive]
    net_bps_values = [float(trade.net_bps or 0.0) for trade in decisive]
    positive_bps = sum(max(0.0, value) for value in net_bps_values)
    negative_bps = sum(min(0.0, value) for value in net_bps_values)
    equity = peak = 100.0
    max_drawdown_pct = None
    if risk_per_trade_pct is not None:
        if not isfinite(risk_per_trade_pct) or not 0 < risk_per_trade_pct <= 10:
            raise ValueError("risk_per_trade_pct must be greater than 0 and at most 10")
        risk_fraction = risk_per_trade_pct / 100.0
        max_drawdown_pct = 0.0
        for value in net_returns:
            equity *= max(0.0, 1.0 + value * risk_fraction)
            peak = max(peak, equity)
            if peak > 0:
                max_drawdown_pct = max(
                    max_drawdown_pct, (peak - equity) / peak * 100.0
                )
    equity_r = peak_r = drawdown_r = 0.0
    for value in net_returns:
        equity_r += value
        peak_r = max(peak_r, equity_r)
        drawdown_r = max(drawdown_r, peak_r - equity_r)
    win_rate = len(wins) / len(decisive) * 100 if decisive else None
    interval = _wilson_interval(len(wins), len(decisive))
    return {
        "signals": len(trades),
        "closed": len(decisive),
        "wins": len(wins),
        "losses": sum(trade.outcome == "LOSS" for trade in decisive),
        "ambiguous_adverse": sum(trade.outcome == "AMBIGUOUS" for trade in decisive),
        "no_entry": sum(trade.outcome == "NO_ENTRY" for trade in trades),
        "no_exit": sum(trade.outcome == "NO_EXIT" for trade in trades),
        "no_data": sum(trade.outcome == "NO_DATA" for trade in trades),
        "win_rate_pct": round(win_rate, 2) if win_rate is not None else None,
        "win_rate_95pct_ci": interval,
        # The legacy profit_factor is risk-normalized (R); expose its unit and
        # a separate equal-notional bps profit factor to prevent mixed-unit reading.
        "profit_factor": round(positive / abs(negative), 4) if negative < 0 else None,
        "profit_factor_unit": "R",
        "profit_factor_net_bps": (
            round(positive_bps / abs(negative_bps), 4) if negative_bps < 0 else None
        ),
        "total_net_bps": round(sum(net_bps_values), 3) if decisive else None,
        "expectancy_net_r": round(sum(net_returns) / len(net_returns), 5) if net_returns else None,
        "expectancy_net_bps": (
            round(sum(net_bps_values) / len(net_bps_values), 3) if decisive else None
        ),
        "max_drawdown_r": round(drawdown_r, 5),
        "risk_per_trade_pct": risk_per_trade_pct,
        "max_drawdown_pct": (
            round(max_drawdown_pct, 3) if max_drawdown_pct is not None else None
        ),
        "false_positive_rate_pct": round(
            sum(trade.false_positive for trade in decisive) / len(decisive) * 100, 2
        ) if decisive else None,
    }


def compare_variants(
    trades: list[SimulatedTrade], *, risk_per_trade_pct: float | None = None
) -> dict[str, dict[str, Any]]:
    variants = sorted({trade.variant for trade in trades})
    return {
        variant: summarize_trades(
            [trade for trade in trades if trade.variant == variant],
            risk_per_trade_pct=risk_per_trade_pct,
        )
        for variant in variants
    }


def trades_as_dicts(trades: list[SimulatedTrade]) -> list[dict[str, Any]]:
    return [asdict(trade) for trade in trades]
