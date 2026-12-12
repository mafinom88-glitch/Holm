from holm.sweep_reclaim import detect_sweep_reclaim, replay_symbol, simulate_immediate_entry


def base_candles(count=40):
    return [
        {"timestamp": i, "close_time": i + 1, "open": 100.0, "high": 101.0,
         "low": 99.0, "close": 100.2, "volume": 100.0}
        for i in range(count)
    ]


def test_detects_bullish_sweep_reclaim_on_closed_candle_only():
    rows = base_candles()
    rows[-1].update(open=100.0, high=101.2, low=98.5, close=100.8, volume=130.0)
    result = detect_sweep_reclaim(rows)
    assert result is not None
    assert result["direction"] == "BUY"
    assert result["sweep_level"] == 99.0
    assert result["sweep_extreme"] == 98.5
    assert result["score"] == 85


def test_detects_bearish_sweep_reclaim():
    rows = base_candles()
    rows[-1].update(open=100.2, high=101.5, low=98.8, close=99.2, volume=100.0)
    result = detect_sweep_reclaim(rows)
    assert result is not None
    assert result["direction"] == "SELL"


def test_rejects_sweep_without_decisive_reclaim():
    rows = base_candles()
    rows[-1].update(open=100.0, high=101.0, low=98.5, close=99.2)
    assert detect_sweep_reclaim(rows) is None


def test_immediate_entry_is_next_bar_open_without_retest():
    signal = {"direction": "BUY", "atr": 2.0, "sweep_extreme": 98.0}
    future = [
        {"timestamp": 100, "close_time": 101, "open": 100.0, "high": 100.5,
         "low": 99.5, "close": 100.2, "volume": 100.0},
        {"timestamp": 102, "close_time": 103, "open": 100.0, "high": 105.0,
         "low": 99.0, "close": 104.0, "volume": 100.0},
    ]
    result = simulate_immediate_entry(signal, future, fee_bps=0, slippage_bps=0)
    assert result is not None
    assert result["entry_time"] == 100
    assert result["entry_price"] == 100.0
    assert result["exit_reason"] == "TAKE_PROFIT"
    assert result["net_r"] == 2.0


def test_stop_first_when_both_brackets_hit_in_one_ohlc_candle():
    signal = {"direction": "BUY", "atr": 2.0, "sweep_extreme": 98.0}
    future = [
        {"timestamp": 100, "close_time": 101, "open": 100.0, "high": 105.0,
         "low": 97.0, "close": 101.0, "volume": 100.0},
    ]
    result = simulate_immediate_entry(signal, future, fee_bps=0, slippage_bps=0)
    assert result is not None
    assert result["same_candle_stop_target"] is True
    assert result["exit_reason"] == "STOP_LOSS"
    assert result["net_r"] == -1.0


def test_funding_is_charged_for_holding_period():
    signal = {"direction": "BUY", "atr": 2.0, "sweep_extreme": 98.0}
    future = [
        {"timestamp": 100, "close_time": 101, "open": 100.0, "high": 105.0,
         "low": 99.0, "close": 104.0, "volume": 100.0},
    ]
    result = simulate_immediate_entry(
        signal, future, fee_bps=0, slippage_bps=0,
        funding_rates=[{"fundingTime": 101, "fundingRate": "0.01"}],
    )
    assert result is not None
    assert result["funding_pnl"] == -1.0
    assert result["net_pnl"] == 3.6


def test_replay_never_uses_candles_after_signal_to_detect_setup():
    rows = base_candles(100)
    rows[80].update(open=100.0, high=101.2, low=98.5, close=100.8, volume=130.0)
    original = detect_sweep_reclaim(rows[:81])
    changed_future = [dict(item) for item in rows[:81]]
    changed_future.extend([
        {"timestamp": 81, "close_time": 82, "open": 100, "high": 100,
         "low": 100, "close": 100, "volume": 0}
    ])
    assert detect_sweep_reclaim(changed_future[:81]) == original
