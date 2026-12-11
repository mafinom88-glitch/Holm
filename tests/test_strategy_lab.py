from __future__ import annotations

import pytest

from scripts.run_strategy_lab import adx, atr, ema, replay, rsi, signal_series


def candles_from_closes(closes: list[float]) -> list[dict]:
    return [
        {
            "timestamp": i * 60_000,
            "close_time": (i + 1) * 60_000 - 1,
            "open": value - 0.1,
            "high": value + 0.5,
            "low": value - 0.5,
            "close": value,
            "volume": 100.0,
        }
        for i, value in enumerate(closes)
    ]


def test_indicators_return_aligned_finite_series() -> None:
    values = [100.0 + i * 0.1 for i in range(250)]
    bars = candles_from_closes(values)
    assert len(ema(values, 20)) == len(values)
    assert len(rsi(values, 2)) == len(values)
    ranges = atr(bars)
    assert len(ranges) == len(values)
    assert all(value >= 0 for value in ranges)


def test_donchian_breakout_uses_only_prior_completed_range() -> None:
    closes = [100.0] * 210 + [102.0] + [102.0] * 40
    bars = candles_from_closes(closes)
    bars[210]["high"] = 103.0
    bars[210]["volume"] = 500.0
    signals = signal_series(bars, "donchian_breakout")
    assert signals[209] == 0
    assert signals[210] == 1


def test_unknown_strategy_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown strategy"):
        signal_series(candles_from_closes([100.0] * 220), "made_up")


def test_replay_is_shadow_only_and_returns_net_trade_metrics() -> None:
    closes = [100.0 + i * 0.05 for i in range(320)]
    bars = candles_from_closes(closes)
    # A deterministic long breakout at signal candle 220.
    bars[220]["close"] = 120.0
    bars[220]["high"] = 120.5
    bars[220]["volume"] = 500.0
    bars[221]["open"] = 120.0
    bars[221]["high"] = 126.0
    bars[221]["low"] = 119.5
    bars[221]["close"] = 125.0
    result = replay("BTCUSDT", "1h", bars, "donchian_breakout", [])
    assert result["data_status"] == "OK"
    assert result["symbol"] == "BTCUSDT"
    assert isinstance(result["trades"], list)
    assert all("net_r" in trade and "fees" in trade for trade in result["trades"])
    assert (
        result["in_sample"]["trades"] + result["out_of_sample"]["trades"]
        <= len(result["trades"])
    )



def test_adx_filter_is_finite_and_does_not_increase_signal_count() -> None:
    closes = [100.0 + i * 0.05 for i in range(260)]
    bars = candles_from_closes(closes)
    strength = adx(bars)
    assert len(strength) == len(bars)
    assert all(value >= 0 for value in strength)
    base = signal_series(bars, "rsi_trend_reversion")
    filtered = signal_series(bars, "rsi_trend_reversion_adx20")
    stricter = signal_series(bars, "rsi_trend_reversion_adx30")
    assert sum(bool(value) for value in filtered) <= sum(bool(value) for value in base)
    assert sum(bool(value) for value in stricter) <= sum(bool(value) for value in filtered)
