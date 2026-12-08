from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from statistics import mean
from typing import Any


@dataclass(frozen=True)
class StrategyEvidence:
    strategy: str
    family: str
    timeframe: str
    direction: str
    strength: float
    confidence: float
    note: str
    source: str = "ohlcv"
    data_quality: str = "valid"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HybridResult:
    direction: str
    fixed_direction: str
    regime: str
    scanner_role: str
    adaptive_quality_score: int
    fixed_quality_score: int
    conflict: bool
    conflict_reason: str | None
    family_scores: dict[str, float]
    weights: dict[str, float]
    evidence: tuple[StrategyEvidence, ...] = ()
    unavailable: tuple[str, ...] = ()


FAMILY_WEIGHTS: dict[str, dict[str, float]] = {
    "default": {
        "structure": 1.20, "smc": 1.15, "wyckoff": 0.80,
        "levels": 0.75, "auction": 0.90, "momentum": 0.85,
        "order_flow": 0.90,
    },
    "bull": {
        "structure": 1.25, "smc": 1.15, "wyckoff": 0.70,
        "levels": 0.70, "auction": 0.85, "momentum": 1.00,
        "order_flow": 0.90,
    },
    "bear": {
        "structure": 1.25, "smc": 1.15, "wyckoff": 0.70,
        "levels": 0.70, "auction": 0.85, "momentum": 1.00,
        "order_flow": 0.90,
    },
    "range": {
        "structure": 0.75, "smc": 1.05, "wyckoff": 1.20,
        "levels": 1.25, "auction": 1.00, "momentum": 0.55,
        "order_flow": 0.90,
    },
    "high_volatility": {
        "structure": 0.90, "smc": 1.00, "wyckoff": 0.75,
        "levels": 0.70, "auction": 0.80, "momentum": 0.75,
        "order_flow": 1.15,
    },
    "low_liquidity": {
        "structure": 0.85, "smc": 0.80, "wyckoff": 0.70,
        "levels": 0.75, "auction": 0.50, "momentum": 0.60,
        "order_flow": 0.40,
    },
    "accumulation": {
        "structure": 0.75, "smc": 1.10, "wyckoff": 1.35,
        "levels": 1.15, "auction": 1.00, "momentum": 0.55,
        "order_flow": 0.90,
    },
    "distribution": {
        "structure": 0.75, "smc": 1.10, "wyckoff": 1.35,
        "levels": 1.15, "auction": 1.00, "momentum": 0.55,
        "order_flow": 0.90,
    },
}


def _valid_candles(candles: list[dict[str, Any]]) -> bool:
    if len(candles) < 30:
        return False
    try:
        for candle in candles:
            values = [float(candle[key]) for key in ("open", "high", "low", "close", "volume")]
            op, high, low, close, volume = values
            if not all(isfinite(value) for value in values):
                return False
            if low <= 0 or high < max(op, close) or low > min(op, close):
                return False
            if volume < 0:
                return False
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


def _swing_indices(candles: list[dict[str, Any]], side: str, left: int = 2,
                   right: int = 2) -> list[int]:
    key = "high" if side == "high" else "low"
    found: list[int] = []
    for index in range(left, len(candles) - right):
        value = float(candles[index][key])
        before = [float(candles[pos][key]) for pos in range(index - left, index)]
        after = [float(candles[pos][key]) for pos in range(index + 1, index + right + 1)]
        if side == "high" and all(value > x for x in before) and all(value >= x for x in after):
            found.append(index)
        if side == "low" and all(value < x for x in before) and all(value <= x for x in after):
            found.append(index)
    return found


def _evidence(strategy: str, family: str, timeframe: str, direction: str,
              strength: float, confidence: float, note: str,
              source: str = "ohlcv") -> StrategyEvidence:
    return StrategyEvidence(
        strategy, family, timeframe, direction,
        max(-1.0, min(1.0, strength)),
        max(0.0, min(1.0, confidence)), note, source,
    )


def _atr_pct(candles: list[dict[str, Any]], period: int = 14) -> float:
    ranges = []
    for index in range(1, len(candles)):
        candle = candles[index]
        previous = float(candles[index - 1]["close"])
        ranges.append(max(
            float(candle["high"]) - float(candle["low"]),
            abs(float(candle["high"]) - previous),
            abs(float(candle["low"]) - previous),
        ))
    close = float(candles[-1]["close"])
    return (mean(ranges[-period:]) / close * 100.0) if ranges and close > 0 else 0.0


def _regime(candles_by_timeframe: dict[str, list[dict[str, Any]]],
            quote_volume_usdt: float | None = None) -> str:
    anchor = candles_by_timeframe.get("4h") or candles_by_timeframe.get("1h") or []
    if not _valid_candles(anchor):
        return "default"
    closes = [float(row["close"]) for row in anchor]
    fast, slow = mean(closes[-8:]), mean(closes[-21:])
    atr_pct = _atr_pct(anchor)
    volumes = [float(row["volume"]) for row in anchor]
    volume_ratio = volumes[-1] / mean(volumes[-21:-1]) if mean(volumes[-21:-1]) > 0 else 1.0
    if quote_volume_usdt is not None and quote_volume_usdt < 5_000_000:
        return "low_liquidity"
    if atr_pct >= 3.0:
        return "high_volatility"
    if fast > slow * 1.002 and closes[-1] > fast:
        return "bull"
    if fast < slow * 0.998 and closes[-1] < fast:
        return "bear"
    if atr_pct < 0.8 and volume_ratio >= 1.25:
        recent = anchor[-20:]
        recent_high = max(float(x["high"]) for x in recent)
        recent_low = min(float(x["low"]) for x in recent)
        midpoint = (recent_high + recent_low) / 2
        return "accumulation" if closes[-1] < midpoint else "distribution"
    return "range"


def _strategy_evidence(candles_by_timeframe: dict[str, list[dict[str, Any]]],
                       order_flow: dict[str, dict[str, float]] | None = None,
                       quote_volume_usdt: float | None = None
                       ) -> tuple[list[StrategyEvidence], list[str], str]:
    evidence: list[StrategyEvidence] = []
    unavailable: list[str] = []
    regime = _regime(candles_by_timeframe, quote_volume_usdt)

    for timeframe, candles in candles_by_timeframe.items():
        if not _valid_candles(candles):
            unavailable.append(f"{timeframe}:invalid_or_insufficient_ohlcv")
            continue
        closes = [float(row["close"]) for row in candles]
        highs = [float(row["high"]) for row in candles]
        lows = [float(row["low"]) for row in candles]
        volumes = [float(row["volume"]) for row in candles]
        last = closes[-1]
        fast, slow = mean(closes[-8:]), mean(closes[-21:])
        direction = "BUY" if fast > slow and last > fast else (
            "SELL" if fast < slow and last < fast else "NEUTRAL"
        )
        if direction != "NEUTRAL":
            evidence.append(_evidence(
                "trend_alignment", "structure", timeframe, direction, 0.55, 0.65,
                "8/21 close-mean alignment; trend context, not an independent vote",
            ))

        # Confirmed pivots only: the right-side bars have already closed.
        swing_highs = _swing_indices(candles[-80:], "high")
        swing_lows = _swing_indices(candles[-80:], "low")
        if len(swing_highs) >= 2 and len(swing_lows) >= 2:
            prior_high = highs[-80:][swing_highs[-2]]
            latest_high = highs[-80:][swing_highs[-1]]
            prior_low = lows[-80:][swing_lows[-2]]
            latest_low = lows[-80:][swing_lows[-1]]
            if latest_high > prior_high and latest_low > prior_low:
                evidence.append(_evidence(
                    "market_structure", "structure", timeframe, "BUY", 0.85, 0.82,
                    "Confirmed higher-high / higher-low swing sequence",
                ))
            elif latest_high < prior_high and latest_low < prior_low:
                evidence.append(_evidence(
                    "market_structure", "structure", timeframe, "SELL", 0.85, 0.82,
                    "Confirmed lower-high / lower-low swing sequence",
                ))
            # BOS and CHoCH are represented only after a closed candle crosses a confirmed pivot.
            if last > latest_high and direction == "BUY":
                evidence.append(_evidence(
                    "bos", "structure", timeframe, "BUY", 0.9, 0.85,
                    "Closed candle broke the latest confirmed swing high",
                ))
            elif last < latest_low and direction == "SELL":
                evidence.append(_evidence(
                    "bos", "structure", timeframe, "SELL", 0.9, 0.85,
                    "Closed candle broke the latest confirmed swing low",
                ))
            elif last < latest_low and direction == "BUY":
                evidence.append(_evidence(
                    "choch", "structure", timeframe, "SELL", 0.75, 0.72,
                    "Closed candle broke the confirmed higher-low structure",
                ))
            elif last > latest_high and direction == "SELL":
                evidence.append(_evidence(
                    "choch", "structure", timeframe, "BUY", 0.75, 0.72,
                    "Closed candle broke the confirmed lower-high structure",
                ))

        # ICT/SMC: displacement FVG, opposing candle OB and sweep/reclaim.
        bodies = [abs(float(row["close"]) - float(row["open"])) for row in candles]
        baseline = mean(bodies[-21:-1]) if len(bodies) >= 21 else 0.0
        if len(candles) >= 3 and baseline > 0:
            first, impulse, third = candles[-3:]
            impulse_body = abs(float(impulse["close"]) - float(impulse["open"]))
            if impulse_body >= baseline * 1.5:
                bullish_gap = float(first["high"]) < float(third["low"])
                bullish_impulse = float(impulse["close"]) > float(impulse["open"])
                if bullish_gap and bullish_impulse:
                    evidence.append(_evidence(
                        "fvg_displacement", "smc", timeframe, "BUY", 0.8, 0.8,
                        "Bullish displacement left a three-candle "
                        "fair-value gap",
                    ))
                elif (
                    float(first["low"]) > float(third["high"])
                    and float(impulse["close"]) < float(impulse["open"])
                ):
                    evidence.append(_evidence(
                        "fvg_displacement", "smc", timeframe, "SELL", 0.8, 0.8,
                        "Bearish displacement left a three-candle fair-value gap",
                    ))
        prior_high = max(highs[-11:-1])
        prior_low = min(lows[-11:-1])
        if lows[-1] < prior_low and closes[-1] > prior_low:
            evidence.append(_evidence(
                "liquidity_sweep", "smc", timeframe, "BUY", 0.75, 0.78,
                "Sell-side liquidity sweep and close back above the prior low",
            ))
        elif highs[-1] > prior_high and closes[-1] < prior_high:
            evidence.append(_evidence(
                "liquidity_sweep", "smc", timeframe, "SELL", 0.75, 0.78,
                "Buy-side liquidity sweep and close back below the prior high",
            ))

        # Wyckoff proxy: range-bound base plus a spring/upthrust and volume expansion.
        box_high, box_low = max(highs[-21:-1]), min(lows[-21:-1])
        average_volume = mean(volumes[-21:-1])
        volume_expansion = average_volume > 0 and volumes[-1] >= average_volume * 1.5
        if lows[-1] < box_low and closes[-1] > box_low and volume_expansion:
            evidence.append(_evidence(
                "wyckoff_spring", "wyckoff", timeframe, "BUY", 0.8, 0.68,
                "Potential spring: range-low sweep and reclaim with volume expansion",
            ))
        elif highs[-1] > box_high and closes[-1] < box_high and volume_expansion:
            evidence.append(_evidence(
                "wyckoff_upthrust", "wyckoff", timeframe, "SELL", 0.8, 0.68,
                "Potential upthrust: range-high sweep and rejection with volume expansion",
            ))

        # Order blocks require a closed displacement candle and the last opposing candle.
        if baseline > 0 and bodies[-1] >= baseline * 1.5:
            prior_high, prior_low = max(highs[-21:-1]), min(lows[-21:-1])
            if closes[-1] > prior_high and closes[-1] > float(candles[-1]["open"]):
                opposing = next(
                    (row for row in reversed(candles[-21:-1])
                     if float(row["close"]) < float(row["open"])),
                    None,
                )
                if opposing:
                    evidence.append(_evidence(
                        "bullish_order_block", "smc", timeframe, "BUY", 0.7, 0.68,
                        "Last bearish candle before confirmed bullish displacement",
                    ))
            elif closes[-1] < prior_low and closes[-1] < float(candles[-1]["open"]):
                opposing = next(
                    (row for row in reversed(candles[-21:-1])
                     if float(row["close"]) > float(row["open"])),
                    None,
                )
                if opposing:
                    evidence.append(_evidence(
                        "bearish_order_block", "smc", timeframe, "SELL", 0.7, 0.68,
                        "Last bullish candle before confirmed bearish displacement",
                    ))

        # Supply/demand and support/resistance are zone evidence, not standalone entries.
        recent_high, recent_low = max(highs[-60:]), min(lows[-60:])
        if last <= recent_low * 1.015:
            evidence.append(_evidence(
                "demand_zone", "levels", timeframe, "BUY", 0.45, 0.55,
                "Price is near the recent 60-candle demand/support boundary",
            ))
        elif last >= recent_high * 0.985:
            evidence.append(_evidence(
                "supply_zone", "levels", timeframe, "SELL", 0.45, 0.55,
                "Price is near the recent 60-candle supply/resistance boundary",
            ))
        if len(swing_highs) and len(swing_lows):
            high_index, low_index = swing_highs[-1], swing_lows[-1]
            swing_high = highs[-80:][high_index]
            swing_low = lows[-80:][low_index]
            if swing_high > swing_low:
                retracement = (swing_high - last) / (swing_high - swing_low)
                if low_index < high_index and 0.382 <= retracement <= 0.618:
                    evidence.append(_evidence(
                        "fibonacci_retracement", "levels", timeframe, "BUY", 0.4, 0.5,
                        "Price is in the 38.2%-61.8% retracement of a confirmed upswing",
                    ))
                elif high_index < low_index:
                    down_retracement = (last - swing_low) / (swing_high - swing_low)
                    if 0.382 <= down_retracement <= 0.618:
                        evidence.append(_evidence(
                            "fibonacci_retracement", "levels", timeframe, "SELL", 0.4, 0.5,
                            "Price is in the 38.2%-61.8% retracement of a confirmed downswing",
                        ))

        # Candle-derived auction metrics are explicitly estimates, not trade-level data.
        typical_prices = [
            (float(row["high"]) + float(row["low"]) + float(row["close"])) / 3
            for row in candles[-50:]
        ]
        typical_volumes = volumes[-50:]
        total_volume = sum(typical_volumes)
        if total_volume > 0:
            weighted_price_volume = sum(
                price * volume
                for price, volume in zip(typical_prices, typical_volumes, strict=True)
            )
            candle_vwap = weighted_price_volume / total_volume
            deviation = (last - candle_vwap) / candle_vwap if candle_vwap > 0 else 0.0
            if abs(deviation) >= 0.003:
                side = "BUY" if deviation > 0 else "SELL"
                evidence.append(_evidence(
                    "candle_vwap_proxy", "auction", timeframe, side,
                    min(0.55, abs(deviation) * 50), 0.5,
                    "Price/VWAP context estimated from candle typical price and volume",
                    source="ohlcv_proxy",
                ))
            # A coarse candle-volume POC proxy; it is not a true trade volume profile.
            bins: dict[int, float] = {}
            scale = max(1, min(40, int(len(candles[-50:]) ** 0.5 * 4)))
            floor, ceiling = min(typical_prices), max(typical_prices)
            width = (ceiling - floor) / scale if ceiling > floor else 0.0
            if width > 0:
                for price, volume in zip(typical_prices, typical_volumes, strict=True):
                    bucket = int((price - floor) / width)
                    bins[min(scale - 1, max(0, bucket))] = bins.get(
                        min(scale - 1, max(0, bucket)), 0.0
                    ) + volume
                poc = floor + (max(bins, key=bins.get) + 0.5) * width
                if last > poc * 1.003:
                    evidence.append(_evidence(
                        "candle_volume_poc_proxy", "auction", timeframe, "BUY", 0.3, 0.4,
                        "Price is above a candle-volume point-of-control estimate",
                        source="ohlcv_proxy",
                    ))
                elif last < poc * 0.997:
                    evidence.append(_evidence(
                        "candle_volume_poc_proxy", "auction", timeframe, "SELL", 0.3, 0.4,
                        "Price is below a candle-volume point-of-control estimate",
                        source="ohlcv_proxy",
                    ))

        # Momentum: RSI-like oscillator slope; divergence only uses confirmed swing pivots.
        def rsi_at(end_index: int, close_values: list[float] = closes) -> float:
            sample = close_values[:end_index + 1]
            changes = [sample[pos] - sample[pos - 1] for pos in range(1, len(sample))]
            recent = changes[-14:]
            gains = [max(value, 0.0) for value in recent]
            losses = [max(-value, 0.0) for value in recent]
            avg_gain = mean(gains) if gains else 0.0
            avg_loss = mean(losses) if losses else 0.0
            return 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)

        oscillator = rsi_at(len(closes) - 1)
        momentum_confirms = (
            (direction == "BUY" and oscillator >= 55)
            or (direction == "SELL" and oscillator <= 45)
        )
        if direction != "NEUTRAL" and momentum_confirms:
            evidence.append(_evidence(
                "momentum", "momentum", timeframe, direction, 0.5, 0.6,
                f"Momentum oscillator confirms direction (value {oscillator:.1f})",
            ))
        if len(swing_lows) >= 2:
            first, second = swing_lows[-2], swing_lows[-1]
            offset = len(candles) - len(candles[-80:])
            first_rsi, second_rsi = rsi_at(first + offset), rsi_at(second + offset)
            if (
                lows[-80:][second] < lows[-80:][first]
                and second_rsi > first_rsi + 3
                and second_rsi < 50
            ):
                evidence.append(_evidence(
                    "bullish_divergence_candidate", "momentum", timeframe, "BUY",
                    0.55, 0.58, "Confirmed lower price low with higher RSI pivot low",
                ))
        if len(swing_highs) >= 2:
            first, second = swing_highs[-2], swing_highs[-1]
            offset = len(candles) - len(candles[-80:])
            first_rsi, second_rsi = rsi_at(first + offset), rsi_at(second + offset)
            if (
                highs[-80:][second] > highs[-80:][first]
                and second_rsi < first_rsi - 3
                and second_rsi > 50
            ):
                evidence.append(_evidence(
                    "bearish_divergence_candidate", "momentum", timeframe, "SELL",
                    0.55, 0.58, "Confirmed higher price high with lower RSI pivot high",
                ))

        # True order-flow delta cannot be inferred from OHLCV.
        flow = (order_flow or {}).get(timeframe)
        if (
            flow and flow.get("complete") is True
            and all(key in flow for key in ("delta", "total_volume"))
        ):
            try:
                delta = float(flow["delta"])
                total = float(flow["total_volume"])
            except (TypeError, ValueError, OverflowError):
                delta = total = 0.0
            ratio = delta / total if isfinite(delta) and isfinite(total) and total > 0 else 0.0
            if abs(ratio) >= 0.08:
                side = "BUY" if ratio > 0 else "SELL"
                evidence.append(_evidence(
                    "aggregate_trade_delta", "order_flow", timeframe, side,
                    min(1.0, abs(ratio)), min(0.9, 0.55 + abs(ratio)),
                    "Signed Binance aggregate-trade volume delta",
                    source="aggregate_trades",
                ))
            try:
                trade_vwap = float(flow.get("vwap", 0.0))
                trade_poc = float(flow.get("poc", 0.0))
            except (TypeError, ValueError, OverflowError):
                trade_vwap = trade_poc = 0.0
            if isfinite(trade_vwap) and trade_vwap > 0:
                deviation = (last - trade_vwap) / trade_vwap
                if abs(deviation) >= 0.0015:
                    side = "BUY" if deviation > 0 else "SELL"
                    evidence.append(_evidence(
                        "trade_vwap", "auction", timeframe, side,
                        min(0.7, abs(deviation) * 60), 0.72,
                        "Price relative to VWAP calculated from actual aggregate trades",
                        source="aggregate_trades",
                    ))
            if isfinite(trade_poc) and trade_poc > 0:
                deviation = (last - trade_poc) / trade_poc
                if abs(deviation) >= 0.002:
                    side = "BUY" if deviation > 0 else "SELL"
                    evidence.append(_evidence(
                        "trade_volume_poc", "auction", timeframe, side,
                        min(0.6, abs(deviation) * 40), 0.65,
                        "Price relative to point of control from actual aggregate-trade volume",
                        source="aggregate_trades",
                    ))
        else:
            unavailable.append(f"{timeframe}:true_order_flow_not_fetched")

    # Multi-timeframe evidence is one family so correlated frame votes cannot multiply freely.
    directions = [
        _direction_from_timeframe(candles)
        for candles in candles_by_timeframe.values() if _valid_candles(candles)
    ]
    directional = [item for item in directions if item != "NEUTRAL"]
    if directional:
        buy_count, sell_count = directional.count("BUY"), directional.count("SELL")
        if buy_count != sell_count:
            side = "BUY" if buy_count > sell_count else "SELL"
            ratio = max(buy_count, sell_count) / len(directional)
            evidence.append(_evidence(
                "multi_timeframe_consensus", "structure", "multi",
                side, ratio, min(0.9, 0.5 + ratio / 2),
                f"{max(buy_count, sell_count)} of {len(directional)} valid frames agree",
            ))
    return evidence, unavailable, regime


def compute_strategy_evidence(
    candles_by_timeframe: dict[str, list[dict[str, Any]]],
    *,
    order_flow: dict[str, dict[str, float]] | None = None,
    quote_volume_usdt: float | None = None,
) -> tuple[list[StrategyEvidence], list[str], str]:
    """Compute one market-snapshot evidence set for reuse by ablations."""
    evidence, unavailable, regime = _strategy_evidence(
        candles_by_timeframe, order_flow, quote_volume_usdt
    )
    return list(evidence), list(unavailable), regime


def _direction_from_timeframe(candles: list[dict[str, Any]]) -> str:
    closes = [float(row["close"]) for row in candles]
    fast, slow = mean(closes[-8:]), mean(closes[-21:])
    if fast > slow and closes[-1] > fast:
        return "BUY"
    if fast < slow and closes[-1] < fast:
        return "SELL"
    return "NEUTRAL"


def summarize_aggregate_trades(rows: list[dict[str, Any]]) -> dict[str, float | int | bool] | None:
    """Build true trade-delta, trade-VWAP and trade-volume POC from complete aggTrades."""
    if not rows:
        return None
    parsed: list[tuple[float, float, bool]] = []
    try:
        for row in rows:
            price = float(row["p"])
            quantity = float(row["q"])
            buyer_is_maker = row["m"]
            if (
                not isinstance(buyer_is_maker, bool)
                or not isfinite(price) or not isfinite(quantity)
                or price <= 0 or quantity <= 0
            ):
                return None
            parsed.append((price, quantity, buyer_is_maker))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    total_volume = sum(quantity for _, quantity, _ in parsed)
    if total_volume <= 0:
        return None
    delta = sum(
        -quantity if buyer_is_maker else quantity
        for _, quantity, buyer_is_maker in parsed
    )
    trade_vwap = sum(price * quantity for price, quantity, _ in parsed) / total_volume
    low = min(price for price, _, _ in parsed)
    high = max(price for price, _, _ in parsed)
    bins: dict[int, float] = {}
    bucket_count = min(30, max(1, int(len(parsed) ** 0.5 * 2)))
    width = (high - low) / bucket_count if high > low else 0.0
    if width > 0:
        for price, quantity, _ in parsed:
            bucket = min(bucket_count - 1, max(0, int((price - low) / width)))
            bins[bucket] = bins.get(bucket, 0.0) + quantity
        point_of_control = low + (max(bins, key=bins.get) + 0.5) * width
    else:
        point_of_control = low
    return {
        "delta": delta,
        "total_volume": total_volume,
        "vwap": trade_vwap,
        "poc": point_of_control,
        "trade_count": len(parsed),
        "complete": True,
    }


def _score(evidence: list[StrategyEvidence], weights: dict[str, float]
           ) -> tuple[int, dict[str, float], bool, str | None, str]:
    # Average within each family first: correlated indicators do not get additive full votes.
    family_values: dict[str, list[tuple[float, float]]] = {}
    for item in evidence:
        if item.direction not in {"BUY", "SELL"} or item.confidence < 0.4:
            continue
        signed = item.strength if item.direction == "BUY" else -item.strength
        family_values.setdefault(item.family, []).append((signed, item.confidence))
    family_scores = {
        family: sum(value * confidence for value, confidence in values)
        / sum(confidence for _, confidence in values)
        for family, values in family_values.items()
    }
    # A material opposite view from two strong families is a hard conflict.
    positive = [name for name, value in family_scores.items() if value >= 0.65]
    negative = [name for name, value in family_scores.items() if value <= -0.65]
    conflict = bool(positive and negative)
    reason = (
        f"Opposing high-confidence families: BUY={','.join(positive)}; SELL={','.join(negative)}"
        if conflict else None
    )
    weighted = sum(
        max(-1.0, min(1.0, value)) * weights.get(family, 1.0)
        for family, value in family_scores.items()
    )
    total_weight = sum(weights.get(family, 1.0) for family in family_scores)
    normalized = weighted / total_weight if total_weight else 0.0
    # Quality measures evidence strength, not bullish/bearish polarity.
    # Mirrored BUY and SELL evidence must receive the same quality score.
    quality = 50 if conflict else round(
        50 + 50 * abs(max(-1.0, min(1.0, normalized)))
    )
    direction = "NEUTRAL" if conflict or abs(normalized) < 0.12 else (
        "BUY" if normalized > 0 else "SELL"
    )
    return quality, family_scores, conflict, reason, direction


def evaluate_hybrid(
    candles_by_timeframe: dict[str, list[dict[str, Any]]],
    *,
    order_flow: dict[str, dict[str, float]] | None = None,
    quote_volume_usdt: float | None = None,
    scanner_role: str = "discovery",
    adaptive: bool = True,
    enabled_families: set[str] | None = None,
    enabled_strategies: set[str] | None = None,
    precomputed_evidence: tuple[list[StrategyEvidence], list[str], str] | None = None,
) -> HybridResult:
    """Evaluate a hybrid stack, optionally reusing one exact evidence snapshot."""
    evidence, unavailable, regime = (
        precomputed_evidence
        if precomputed_evidence is not None
        else _strategy_evidence(candles_by_timeframe, order_flow, quote_volume_usdt)
    )
    evidence = list(evidence)
    unavailable = list(unavailable)
    if enabled_families is not None:
        evidence = [item for item in evidence if item.family in enabled_families]
    if enabled_strategies is not None:
        evidence = [item for item in evidence if item.strategy in enabled_strategies]
    role = scanner_role if scanner_role in {
        "major_liquidity", "high_volatility", "discovery"
    } else "discovery"
    weights = dict(FAMILY_WEIGHTS.get(regime, FAMILY_WEIGHTS["default"])) if adaptive else dict(
        FAMILY_WEIGHTS["default"]
    )
    role_multipliers = {
        "major_liquidity": {
            "structure": 1.10, "smc": 1.05, "wyckoff": 1.00,
            "levels": 0.95, "auction": 1.15, "momentum": 0.90,
            "order_flow": 1.20,
        },
        "high_volatility": {
            "structure": 0.95, "smc": 1.10, "wyckoff": 0.95,
            "levels": 0.85, "auction": 0.95, "momentum": 1.15,
            "order_flow": 1.00,
        },
        "discovery": {},
    }
    if adaptive:
        for family, multiplier in role_multipliers[role].items():
            weights[family] = weights.get(family, 0.0) * multiplier
    score, family_scores, conflict, reason, direction = _score(evidence, weights)
    fixed_score, _, _, _, fixed_direction = _score(
        evidence, FAMILY_WEIGHTS["default"]
    )
    return HybridResult(
        direction=direction,
        fixed_direction=fixed_direction,
        regime=regime,
        scanner_role=role,
        adaptive_quality_score=score,
        fixed_quality_score=fixed_score,
        conflict=conflict,
        conflict_reason=reason,
        family_scores=family_scores,
        weights=weights,
        evidence=tuple(evidence),
        unavailable=tuple(unavailable),
    )
