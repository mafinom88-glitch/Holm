from types import SimpleNamespace

import pytest

from holm.walk_forward import simulate_plan, walk_forward_symbol
from scripts.run_historical_walk_forward import fetch_klines


def candle(timestamp, *, open_=100.0, high=102.0, low=100.5, close=101.0):
    return {
        "timestamp": timestamp, "open": open_, "high": high,
        "low": low, "close": close, "volume": 100.0,
    }


PLAN = {"entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0, "take_profit": 103.0}


def test_same_candle_stop_and_target_is_conservatively_a_loss():
    result = simulate_plan(
        PLAN, [candle(1, open_=100.5, high=104.0, low=98.0, close=102.0)],
        "BUY", fee_bps=0, slippage_bps=0,
    )
    assert result is not None
    assert result["exit_reason"] == "STOP_LOSS"
    assert result["exit_price"] == 99.0
    assert result["net_r"] == -1.0


def test_historical_funding_is_included_in_net_result():
    result = simulate_plan(
        PLAN, [\n            candle(10, open_=100.5, high=102.0, low=100.5, close=101.0),\n            candle(20, open_=101.0, high=103.5, low=100.5, close=103.0),\n        ],
        "BUY", fee_bps=0, slippage_bps=0,
        funding_rates=[{"fundingTime": 15, "fundingRate": "0.01"}],
    )
    assert result is not None
    assert result["exit_reason"] == "TAKE_PROFIT"
    assert result["funding_pnl"] == pytest.approx(-1.01)
    assert result["net_pnl"] == pytest.approx(0.99)


@pytest.mark.asyncio
async def test_historical_kline_pagination_advances_without_duplicates(monkeypatch):
    import holm.walk_forward  # noqa: F401
    import scripts.run_historical_walk_forward as runner

    monkeypatch.setitem(runner.INTERVAL_MS, "15m", 1)
    first = [[i, "1", "2", "0.5", "1.5", "10", i] for i in range(1500)]
    second = [[1500, "1", "2", "0.5", "1.5", "10", 1500]]
    calls = []

    class FakeClient:
        _futures = "https://fapi.binance.com"

        async def _get(self, base, path, params):
            calls.append(dict(params))
            return first if len(calls) == 1 else second

    rows = await fetch_klines(FakeClient(), "BTCUSDT", "15m", 0, 2000)
    assert len(rows) == 1501
    assert len({item["timestamp"] for item in rows}) == 1501
    assert calls[0]["startTime"] == 0
    assert calls[1]["startTime"] == 1500 + 1


def test_walk_forward_analyzer_never_receives_future_candles():
    candles = [candle(i) for i in range(130)]
    observed_signal_indices = []

    def analyzer(symbol, history, min_score):
        last = history[-1]["timestamp"]
        assert all(item["timestamp"] <= last for item in history)
        if last in {80, 100}:
            observed_signal_indices.append(last)
            return SimpleNamespace(status="ALERT_CANDIDATE", score=80, direction="BUY")
        return SimpleNamespace(status="NO_SIGNAL", score=0, direction="NEUTRAL")

    def plan_builder(direction, history, timeframe):
        assert history[-1]["timestamp"] in {80, 100}
        return PLAN

    # Entry at the next bar; next bar hits both barriers and is counted as SL first.
    for signal_index in (80, 100):
        candles[signal_index + 1] = candle(signal_index + 1, high=102, low=100.5)
        candles[signal_index + 2] = candle(signal_index + 2, high=104, low=98, close=100)

    result = walk_forward_symbol(
        "BTCUSDT", "1h", candles, analyzer, plan_builder, [],
        min_score=75, fee_bps=0, slippage_bps=0,
    )
    assert observed_signal_indices == [80, 100]
    assert result["all_periods"]["trades"] == 2
    assert result["out_of_sample"]["trades"] == 1
    assert all(item["exit_reason"] == "STOP_LOSS" for item in result["trades"])
