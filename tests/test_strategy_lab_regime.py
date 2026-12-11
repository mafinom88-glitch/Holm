from __future__ import annotations

import math

from scripts.run_strategy_lab import signal_series


def _rising_market(count: int = 320) -> list[dict[str, float | int]]:
    candles: list[dict[str, float | int]] = []
    for index in range(count):
        close = 100.0 + index * 0.25 + 0.4 * math.sin(index / 5)
        candles.append({
            "timestamp": index * 14_400_000,
            "open": close - 0.05,
            "high": close + 0.05,
            "low": close - 0.05,
            "close": close,
            "volume": 160.0 if index % 7 == 0 else 100.0,
        })
    return candles


def test_regime_filtered_donchian_signals_are_subset_of_baseline() -> None:
    candles = _rising_market()
    baseline = signal_series(candles, "donchian_breakout")
    baseline_indices = {index for index, value in enumerate(baseline) if value}
    assert baseline_indices

    for strategy in (
        "donchian_breakout_adx20",
        "donchian_breakout_adx25",
        "donchian_breakout_trend",
        "donchian_breakout_regime",
    ):
        filtered = signal_series(candles, strategy)
        filtered_indices = {index for index, value in enumerate(filtered) if value}
        assert filtered_indices <= baseline_indices


def test_regime_filter_does_not_read_future_candles() -> None:
    candles = _rising_market()
    original = signal_series(candles, "donchian_breakout_regime")
    cutoff = 250
    altered = [dict(candle) for candle in candles]
    for index in range(cutoff + 1, len(altered)):
        altered[index]["open"] = 10_000.0
        altered[index]["high"] = 10_001.0
        altered[index]["low"] = 9_999.0
        altered[index]["close"] = 10_000.0
    changed = signal_series(altered, "donchian_breakout_regime")
    assert changed[: cutoff + 1] == original[: cutoff + 1]
