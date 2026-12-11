from types import SimpleNamespace

import pytest

from holm.walk_forward import simulate_plan, walk_forward_symbol
from scripts.run_historical_walk_forward import (
    build_diagnostic_breakdowns,
    build_specialist_attribution,
    fetch_klines,
)


def candle(timestamp, *, open_=100.2, high=101.5, low=100.2, close=100.8):
    return {
        "timestamp": timestamp, "close_time": timestamp + 9,
        "open": open_, "high": high,
        "low": low, "close": close, "volume": 100.0,
    }


PLAN = {"entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0, "take_profit": 103.0}


def test_same_candle_stop_and_target_is_conservatively_a_loss():
    result = simulate_plan(
        PLAN,
        [
            candle(1),  # Closed bullish retest confirmation inside the zone.
            candle(2, open_=100.5, high=104.0, low=98.0, close=102.0),
        ],
        "BUY", fee_bps=0, slippage_bps=0,
    )
    assert result is not None
    assert result["confirmation_offset"] == 0
    assert result["confirmation_bars_after_signal"] == 1
    assert result["entry_bars_after_signal"] == 2
    assert result["same_candle_stop_target"] is True
    assert result["entry_price"] == 100.5
    assert result["exit_reason"] == "STOP_LOSS"
    assert result["exit_price"] == 99.0
    assert result["net_r"] == -1.0


def test_historical_funding_is_included_from_next_bar_fill():
    result = simulate_plan(
        PLAN,
        [
            candle(10),
            candle(20, open_=100.5, high=103.5, low=100.2, close=103.0),
        ],
        "BUY", fee_bps=0, slippage_bps=0,
        funding_rates=[{"fundingTime": 25, "fundingRate": "0.01"}],
    )
    assert result is not None
    assert result["entry_time"] == 20
    assert result["exit_reason"] == "TAKE_PROFIT"
    assert result["funding_pnl"] == pytest.approx(-1.005)
    assert result["net_pnl"] == pytest.approx(1.495)


@pytest.mark.parametrize(
    "confirmation",
    [
        candle(1, open_=100.2, high=102.0, low=100.2, close=101.5),  # Close outside zone.
        candle(1, open_=100.8, high=101.0, low=100.2, close=100.5),  # Wrong candle direction.
    ],
)
def test_touch_without_directional_close_inside_zone_is_not_an_entry(confirmation):
    assert simulate_plan(
        PLAN, [confirmation, candle(2, open_=100.5)],
        "BUY", fee_bps=0, slippage_bps=0,
    ) is None


def test_next_bar_open_outside_zone_is_not_chased():
    assert simulate_plan(
        PLAN,
        [candle(1), candle(2, open_=101.2), candle(3, open_=100.5)],
        "BUY", fee_bps=0, slippage_bps=0,
    ) is None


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
    assert calls[1]["startTime"] == 1500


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

    # First future bar confirms; the following execution bar hits both barriers.
    for signal_index in (80, 100):
        candles[signal_index + 1] = candle(signal_index + 1)
        candles[signal_index + 2] = candle(
            signal_index + 2, open_=100.5, high=104, low=98, close=100
        )

    result = walk_forward_symbol(
        "BTCUSDT", "1h", candles, analyzer, plan_builder, [],
        min_score=75, fee_bps=0, slippage_bps=0,
    )
    assert observed_signal_indices == [80, 100]
    assert result["all_periods"]["trades"] == 2
    assert result["out_of_sample"]["trades"] == 1
    assert all(item["exit_reason"] == "STOP_LOSS" for item in result["trades"])



def test_diagnostic_breakdowns_exclude_in_sample_trades_crossing_split():
    results = [{
        "split_timestamp": 100,
        "trades": [
            {"signal_time": 80, "entry_time": 81, "exit_time": 90,
             "symbol": "BTCUSDT", "timeframe": "1h", "direction": "BUY",
             "score": 78, "exit_reason": "TAKE_PROFIT", "net_r": 1.5},
            {"signal_time": 90, "entry_time": 99, "exit_time": 110,
             "symbol": "BTCUSDT", "timeframe": "1h", "direction": "SELL",
             "score": 90, "exit_reason": "STOP_LOSS", "net_r": -1.0},
            {"signal_time": 110, "entry_time": 111, "exit_time": 120,
             "symbol": "ETHUSDT", "timeframe": "15m", "direction": "SELL",
             "score": 85, "exit_reason": "TAKE_PROFIT", "net_r": 2.0},
        ],
    }]
    report, out_of_sample = build_diagnostic_breakdowns(results)
    assert report["clean_in_sample_trades"] == 1
    assert report["excluded_boundary_crossing_trades"] == 1
    assert report["out_of_sample_trades"] == 1
    assert report["in_sample"]["score_band"]["75-79"]["total_net_r"] == 1.5
    assert report["out_of_sample"]["timeframe"]["15m"]["trades"] == 1
    assert out_of_sample[0]["symbol"] == "ETHUSDT"


def test_walk_forward_records_shadow_specialist_diagnostics_without_vetoing():
    candles = [candle(i) for i in range(130)]

    def analyzer(symbol, history, min_score):
        if history[-1]["timestamp"] == 80:
            return SimpleNamespace(
                status="ALERT_CANDIDATE", score=80, direction="BUY",
                evidence=[], cautions=[],
            )
        return SimpleNamespace(status="NO_SIGNAL", score=0, direction="NEUTRAL")

    result = walk_forward_symbol(
        "BTCUSDT", "1h", candles, analyzer, lambda *_: PLAN, [],
        min_score=75, fee_bps=0, slippage_bps=0,
    )
    assert result["all_periods"]["trades"] == 1
    diagnostics = result["trades"][0]["specialist_diagnostics"]
    assert diagnostics["mode"] == "SHADOW_ONLY"
    assert diagnostics["changes_signal_eligibility"] is False
    assert {item["name"] for item in diagnostics["specialists"]} == {
        "market_structure", "ict_liquidity", "auction_volume",
        "order_flow", "volatility_regime", "risk_plan",
    }


def test_policy_screen_uses_in_sample_for_eligibility_and_never_selects_automatically():
    from scripts.run_historical_walk_forward import build_policy_screen

    def trade(index, net_r, *, score=80, conflict=False):
        return {
            "net_r": net_r, "direction": "BUY", "score": score,
            "entry_time": index, "exit_time": index + 1,
            "specialist_diagnostics": {
                "primary_direction_conflict": conflict,
                "specialists": [{
                    "name": "market_structure", "status": "OBSERVED",
                    "direction": "BUY",
                }],
            },
        }

    training = [
        trade(i * 2, 2.0 if i % 3 else -0.5)
        for i in range(60)
    ]
    validation = [trade(1000 + i * 2, -1.0) for i in range(60)]
    result = build_policy_screen(training, validation)
    assert result["policy_selected"] is None
    assert result["policies"]["baseline"]["status"] == "OOS_VALIDATION_REQUIRED"
    assert result["policies"]["baseline"]["in_sample"]["expectancy_r"] > 0
    assert result["policies"]["baseline"]["in_sample"]["profit_factor"] > 1
    assert result["policies"]["baseline"]["out_of_sample"]["expectancy_r"] == -1.0
    assert "must not be used to tune" in result["warning"]


def test_policy_screen_does_not_qualify_negative_or_small_in_sample_filters():
    from scripts.run_historical_walk_forward import build_policy_screen

    trades = [{
        "net_r": -0.2, "direction": "BUY", "score": 80,
        "specialist_diagnostics": {"specialists": []},
    } for _ in range(49)]
    result = build_policy_screen(trades, trades)
    assert result["policies"]["baseline"]["status"] == "NOT_ELIGIBLE_IN_SAMPLE"


def test_specialist_attribution_separates_agreement_opposition_and_abstention():
    trades = [
        {"direction": "BUY", "net_r": 2.0, "entry_time": 1, "exit_time": 2,
         "specialist_diagnostics": {"primary_direction": "BUY", "specialists": [
             {"name": "structure", "status": "OBSERVED", "direction": "BUY"},
             {"name": "flow", "status": "ABSTAIN", "direction": "NEUTRAL"},
             {"name": "regime", "status": "OBSERVED", "direction": "NEUTRAL"},
         ]}},
        {"direction": "BUY", "net_r": -1.0, "entry_time": 3, "exit_time": 4,
         "specialist_diagnostics": {"primary_direction": "BUY", "specialists": [
             {"name": "structure", "status": "OBSERVED", "direction": "SELL"},
             {"name": "flow", "status": "ABSTAIN", "direction": "NEUTRAL"},
             {"name": "regime", "status": "OBSERVED", "direction": "NEUTRAL"},
         ]}},
    ]
    result = build_specialist_attribution(trades)
    assert result["structure"]["AGREES"]["trades"] == 1
    assert result["structure"]["OPPOSES"]["trades"] == 1
    assert result["flow"]["ABSTAIN"]["trades"] == 2
    assert result["regime"]["CONTEXT_ONLY"]["trades"] == 2


def test_execution_diagnostics_separate_retest_delay_and_same_candle_ambiguity():
    from scripts.run_historical_walk_forward import build_execution_diagnostics

    trades = [
        {"net_r": -1.0, "confirmation_bars_after_signal": 1,
         "same_candle_stop_target": True},
        {"net_r": 2.0, "confirmation_bars_after_signal": 3,
         "same_candle_stop_target": False},
        {"net_r": -0.5, "confirmation_bars_after_signal": 7,
         "same_candle_stop_target": False},
    ]
    report = build_execution_diagnostics(trades[:2], trades[1:])
    train = report["in_sample"]
    validation = report["out_of_sample"]
    assert train["confirmation_delay"]["1_bar"]["trades"] == 1
    assert train["confirmation_delay"]["2_to_4_bars"]["trades"] == 1
    assert train["same_candle_barrier_ambiguity"]["both_barriers_hit"]["trades"] == 1
    assert validation["confirmation_delay"]["5_to_8_bars"]["trades"] == 1
    assert validation["same_candle_barrier_ambiguity"]["not_both"]["trades"] == 2
