from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from statistics import mean
from typing import Any


@dataclass(frozen=True)
class SpecialistResult:
    name: str
    status: str
    direction: str
    evidence: str
    value: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _valid_rows(rows: list[dict[str, Any]], minimum: int) -> bool:
    if len(rows) < minimum:
        return False
    fields = ("open", "high", "low", "close", "volume")
    try:
        for row in rows:
            values = {key: float(row[key]) for key in fields}
            if not all(isfinite(value) for value in values.values()):
                return False
            if values["high"] < max(values["open"], values["close"]):
                return False
            if values["low"] > min(values["open"], values["close"]):
                return False
            if values["high"] < values["low"] or values["volume"] < 0:
                return False
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


def _abstain(name: str, reason: str) -> SpecialistResult:
    return SpecialistResult(name, "ABSTAIN", "NEUTRAL", reason)


def structure_specialist(rows: list[dict[str, Any]]) -> SpecialistResult:
    """Detect a close beyond the prior 20-candle range; no moving-average vote."""
    if not _valid_rows(rows, 21):
        return _abstain("market_structure", "insufficient_or_invalid_ohlcv")
    prior = rows[-21:-1]
    close = float(rows[-1]["close"])
    prior_high = max(float(row["high"]) for row in prior)
    prior_low = min(float(row["low"]) for row in prior)
    if close > prior_high:
        return SpecialistResult(
            "market_structure", "OBSERVED", "BUY", "close_broke_prior_20_bar_high", 1.0
        )
    if close < prior_low:
        return SpecialistResult(
            "market_structure", "OBSERVED", "SELL", "close_broke_prior_20_bar_low", -1.0
        )
    return _abstain("market_structure", "no_confirmed_20_bar_range_break")


def ict_liquidity_specialist(rows: list[dict[str, Any]]) -> SpecialistResult:
    """Detect a fresh three-candle FVG only when its middle candle displaces."""
    if not _valid_rows(rows, 23):
        return _abstain("ict_liquidity", "insufficient_or_invalid_ohlcv")
    first, impulse, third = rows[-3:]
    bodies = [abs(float(row["close"]) - float(row["open"])) for row in rows[-23:-3]]
    baseline = mean(bodies) if bodies else 0.0
    impulse_body = abs(float(impulse["close"]) - float(impulse["open"]))
    if baseline <= 0 or impulse_body < baseline * 1.5:
        return _abstain("ict_liquidity", "no_displacement")
    if (
        float(impulse["close"]) > float(impulse["open"])
        and float(first["high"]) < float(third["low"])
    ):
        return SpecialistResult(
            "ict_liquidity", "OBSERVED", "BUY", "bullish_displacement_fvg", 1.0
        )
    if (
        float(impulse["close"]) < float(impulse["open"])
        and float(first["low"]) > float(third["high"])
    ):
        return SpecialistResult(
            "ict_liquidity", "OBSERVED", "SELL", "bearish_displacement_fvg", -1.0
        )
    return _abstain("ict_liquidity", "no_fresh_directional_displacement_fvg")


def auction_volume_specialist(rows: list[dict[str, Any]]) -> SpecialistResult:
    """Require both volume expansion and directional close location."""
    if not _valid_rows(rows, 21):
        return _abstain("auction_volume", "insufficient_or_invalid_ohlcv")
    baseline = mean(float(row["volume"]) for row in rows[-21:-1])
    current = rows[-1]
    high, low = float(current["high"]), float(current["low"])
    span = high - low
    if baseline <= 0 or span <= 0:
        return _abstain("auction_volume", "volume_or_range_unavailable")
    volume_ratio = float(current["volume"]) / baseline
    close_location = (float(current["close"]) - low) / span
    if volume_ratio < 1.5:
        return _abstain("auction_volume", "no_50_percent_volume_expansion")
    if close_location >= 0.75:
        return SpecialistResult(
            "auction_volume", "OBSERVED", "BUY",
            "volume_expansion_with_upper_quartile_close", volume_ratio,
        )
    if close_location <= 0.25:
        return SpecialistResult(
            "auction_volume", "OBSERVED", "SELL",
            "volume_expansion_with_lower_quartile_close", -volume_ratio,
        )
    return _abstain("auction_volume", "expanded_volume_without_directional_close")


def order_flow_specialist(
    flow: dict[str, Any] | None,
) -> SpecialistResult:
    """Use only complete trade-flow aggregates; missing flow is an abstention."""
    if not isinstance(flow, dict):
        return _abstain("order_flow", "order_flow_unavailable")
    try:
        complete = flow.get("complete") is True
        delta = float(flow["delta"])
        total = float(flow["total_volume"])
        if (
            not complete or not isfinite(delta) or not isfinite(total)
            or total <= 0 or abs(delta) > total
        ):
            return _abstain("order_flow", "order_flow_incomplete_or_invalid")
    except (KeyError, TypeError, ValueError, OverflowError):
        return _abstain("order_flow", "order_flow_incomplete_or_invalid")
    ratio = delta / total
    if ratio >= 0.08:
        return SpecialistResult(
            "order_flow", "OBSERVED", "BUY", "positive_aggressive_volume_delta", ratio
        )
    if ratio <= -0.08:
        return SpecialistResult(
            "order_flow", "OBSERVED", "SELL", "negative_aggressive_volume_delta", ratio
        )
    return _abstain("order_flow", "delta_below_directional_threshold")


def volatility_regime_specialist(rows: list[dict[str, Any]]) -> SpecialistResult:
    """Classify recent true-range expansion; deliberately emits no trade direction."""
    if not _valid_rows(rows, 51):
        return _abstain("volatility_regime", "insufficient_or_invalid_ohlcv")
    ranges = [
        max(
            float(row["high"]) - float(row["low"]),
            abs(float(row["high"]) - float(rows[index - 1]["close"])),
            abs(float(row["low"]) - float(rows[index - 1]["close"])),
        )
        for index, row in enumerate(rows)
        if index > 0
    ]
    recent = mean(ranges[-14:])
    baseline = mean(ranges[-50:-14])
    if baseline <= 0:
        return _abstain("volatility_regime", "baseline_true_range_unavailable")
    ratio = recent / baseline
    regime = "HIGH_VOLATILITY" if ratio >= 1.5 else (
        "LOW_VOLATILITY" if ratio <= 0.7 else "NORMAL_VOLATILITY"
    )
    return SpecialistResult(
        "volatility_regime", "OBSERVED", "NEUTRAL", regime.lower(), ratio
    )


def risk_plan_specialist(
    direction: str, plan: dict[str, Any] | None,
) -> SpecialistResult:
    """Validate plan geometry and declared R multiple without generating a vote."""
    if not isinstance(plan, dict):
        return _abstain("risk_plan", "no_complete_entry_plan")
    try:
        low = float(plan["entry_low"])
        high = float(plan["entry_high"])
        stop = float(plan["stop_loss"])
        target = float(plan["take_profit"])
        declared_rr = float(plan["risk_reward"])
        if not all(
            isfinite(value) and value > 0
            for value in (low, high, stop, target, declared_rr)
        ):
            raise ValueError("invalid_price_or_reward_risk")
        if direction == "BUY":
            geometry = stop < low <= high < target
            risk, reward = high - stop, target - high
        elif direction == "SELL":
            geometry = target < low <= high < stop
            risk, reward = stop - low, low - target
        else:
            geometry = False
            risk = reward = 0.0
        actual_rr = reward / risk if risk > 0 else 0.0
        if not geometry or declared_rr < 1.5 or actual_rr < 1.5:
            return _abstain("risk_plan", "invalid_geometry_or_reward_risk")
    except (KeyError, TypeError, ValueError, OverflowError):
        return _abstain("risk_plan", "incomplete_or_invalid_plan")
    return SpecialistResult(
        "risk_plan", "OBSERVED", "NEUTRAL", "valid_plan_geometry_and_minimum_1_5R",
        actual_rr,
    )


def audit_specialists(
    rows: list[dict[str, Any]],
    *,
    direction: str = "NEUTRAL",
    plan: dict[str, Any] | None = None,
    order_flow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return shadow diagnostics only; never changes signal score or eligibility."""
    results = [
        structure_specialist(rows),
        ict_liquidity_specialist(rows),
        auction_volume_specialist(rows),
        order_flow_specialist(order_flow),
        volatility_regime_specialist(rows),
        risk_plan_specialist(direction, plan),
    ]
    votes = {
        item.direction for item in results
        if item.status == "OBSERVED" and item.direction in {"BUY", "SELL"}
    }
    primary = direction if direction in {"BUY", "SELL"} else "NEUTRAL"
    primary_conflicts = [
        {"specialist": item.name, "direction": item.direction}
        for item in results
        if (
            primary in {"BUY", "SELL"}
            and item.status == "OBSERVED"
            and item.direction in {"BUY", "SELL"}
            and item.direction != primary
        )
    ]
    return {
        "mode": "SHADOW_ONLY",
        "primary_direction": primary,
        "specialists": [item.to_dict() for item in results],
        "observed_count": sum(item.status == "OBSERVED" for item in results),
        "abstained_count": sum(item.status == "ABSTAIN" for item in results),
        "directional_votes": sorted(votes),
        "directional_conflict": len(votes) > 1,
        "primary_direction_conflicts": primary_conflicts,
        "primary_direction_conflict": bool(primary_conflicts),
        "changes_signal_score": False,
        "changes_signal_eligibility": False,
    }
