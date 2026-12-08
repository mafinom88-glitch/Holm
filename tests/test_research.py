from holm.research import SimulatedTrade, compare_variants, simulate_trade_path, summarize_trades


def _plan():
    return {
        "entry_low": 100.0,
        "entry_high": 101.0,
        "stop_loss": 98.0,
        "take_profit": 105.0,
        "risk_reward": 2.0,
    }


def _bar(timestamp, *, high, low, close=102.0, open_price=102.0):
    return {
        "timestamp": timestamp,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "volume": 100.0,
    }


def test_replay_does_not_use_signal_candle_or_future_bars():
    trade = simulate_trade_path(
        [_bar(0, high=106, low=97), _bar(900_000, high=103, low=102)],
        variant="A",
        symbol="BTCUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        direction="BUY",
        plan=_plan(),
    )
    assert trade.outcome == "NO_ENTRY"


def test_replay_marks_same_bar_entry_and_both_exits_as_adverse_ambiguity():
    trade = simulate_trade_path(
        [_bar(900_000, high=106, low=97)],
        variant="B",
        symbol="BTCUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        direction="BUY",
        plan=_plan(),
    )
    assert trade.outcome == "AMBIGUOUS"
    assert trade.false_positive
    assert trade.net_r is not None and trade.net_r < 0



def test_replay_fills_at_actual_next_open_when_it_is_inside_entry_zone():
    trade = simulate_trade_path(
        [
            _bar(
                900_000, open_price=100.25, high=103.5, low=100.1, close=103.0,
            ),
            _bar(
                1_800_000, open_price=103.0, high=106.0, low=102.0, close=105.0,
            ),
        ],
        variant="B",
        symbol="BTCUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        direction="BUY",
        plan=_plan(),
        fee_bps_per_side=0,
        slippage_bps_per_side=0,
    )
    expected_r = ((105.0 / 100.25) - 1) / ((100.25 - 98.0) / 100.25)
    assert trade.outcome == "WIN"
    assert abs(trade.net_r - round(expected_r, 5)) < 1e-5


def test_replay_uses_actual_open_for_short_when_it_is_inside_entry_zone():
    plan = {
        "entry_low": 100.0,
        "entry_high": 101.0,
        "stop_loss": 103.0,
        "take_profit": 96.0,
        "risk_reward": 2.0,
    }
    trade = simulate_trade_path(
        [
            _bar(
                900_000, open_price=100.75, high=100.9, low=97.0, close=98.0,
            ),
            _bar(
                1_800_000, open_price=98.0, high=99.0, low=95.0, close=96.0,
            ),
        ],
        variant="C",
        symbol="ETHUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        direction="SELL",
        plan=plan,
        fee_bps_per_side=0,
        slippage_bps_per_side=0,
    )
    expected_r = ((100.75 / 96.0) - 1) / ((103.0 - 100.75) / 100.75)
    assert trade.outcome == "WIN"
    assert abs(trade.net_r - round(expected_r, 5)) < 1e-5

def test_replay_deducts_both_side_fees_and_slippage():
    candles = [
        _bar(900_000, high=103, low=100),
        _bar(1_800_000, high=106, low=102),
    ]
    free = simulate_trade_path(
        candles, variant="A", symbol="BTCUSDT", timeframe="15m",
        signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        fee_bps_per_side=0, slippage_bps_per_side=0,
    )
    charged = simulate_trade_path(
        candles, variant="A", symbol="BTCUSDT", timeframe="15m",
        signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        fee_bps_per_side=5, slippage_bps_per_side=3,
    )
    assert free.outcome == charged.outcome == "WIN"
    assert charged.net_bps < free.net_bps
    assert charged.net_r < free.net_r


def test_no_entry_and_no_data_are_reported_separately():
    no_entry = simulate_trade_path(
        [_bar(900_000, high=99, low=95)],
        variant="C", symbol="ETHUSDT", timeframe="15m",
        signal_candle_open_ms=0, direction="BUY", plan=_plan(),
    )
    no_data = simulate_trade_path(
        [], variant="C", symbol="ETHUSDT", timeframe="15m",
        signal_candle_open_ms=0, direction="BUY", plan=_plan(),
    )
    assert no_entry.outcome == "NO_ENTRY"
    assert no_data.outcome == "NO_DATA"


def test_summary_reports_net_metrics_and_separates_unfilled_signals():
    trades = [
        simulate_trade_path(
            [_bar(900_000, high=103, low=100), _bar(1_800_000, high=106, low=102)],
            variant="A", symbol="BTCUSDT", timeframe="15m",
            signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        ),
        simulate_trade_path(
            [_bar(900_000, high=103, low=100), _bar(1_800_000, high=102, low=97)],
            variant="A", symbol="ETHUSDT", timeframe="15m",
            signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        ),
        simulate_trade_path(
            [_bar(900_000, high=99, low=95)],
            variant="A", symbol="SOLUSDT", timeframe="15m",
            signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        ),
    ]
    summary = summarize_trades(trades, risk_per_trade_pct=1.0)
    assert summary["signals"] == 3
    assert summary["closed"] == 2
    assert summary["no_entry"] == 1
    assert summary["win_rate_pct"] is not None
    assert summary["profit_factor"] is not None
    assert summary["expectancy_net_r"] is not None
    assert summary["max_drawdown_r"] >= 0
    assert summary["max_drawdown_pct"] is not None
    assert summary["false_positive_rate_pct"] is not None


def test_summary_labels_r_profit_factor_and_reports_equal_notional_bps_factor():
    common = {
        "variant": "D", "symbol": "BTCUSDT", "timeframe": "15m",
        "signal_timestamp_ms": 0, "regime": "bull", "scanner": "major_liquidity",
        "bars_held": 2, "false_positive": False,
    }
    trades = [
        SimulatedTrade(**common, outcome="WIN", net_r=2.0, net_bps=100.0),
        SimulatedTrade(**common, outcome="LOSS", net_r=-1.0, net_bps=-300.0),
    ]
    summary = summarize_trades(trades)
    assert summary["profit_factor"] == 2.0
    assert summary["profit_factor_unit"] == "R"
    assert summary["profit_factor_net_bps"] == 0.3333
    assert summary["expectancy_net_bps"] == -100.0
    assert summary["total_net_bps"] == -200.0


def test_variant_comparison_keeps_A_B_C_separate():
    trades = []
    for variant in ("A", "B", "C"):
        trades.append(simulate_trade_path(
            [_bar(900_000, high=103, low=100), _bar(1_800_000, high=106, low=102)],
            variant=variant, symbol="BTCUSDT", timeframe="15m",
            signal_candle_open_ms=0, direction="BUY", plan=_plan(),
        ))
    report = compare_variants(trades)
    assert set(report) == {"A", "B", "C"}
    assert all(report[name]["closed"] == 1 for name in report)



def test_near_ready_score_90_means_exactly_two_soft_entry_conditions_missing(monkeypatch):
    from types import SimpleNamespace

    import holm.research as research

    monkeypatch.setattr(
        research, "analyze_candles",
        lambda symbol, candles, threshold: SimpleNamespace(
            direction="BUY", score=80, status="ALERT_CANDIDATE"
        ),
    )
    monkeypatch.setattr(
        research, "evaluate_hybrid",
        lambda frames, **kwargs: SimpleNamespace(
            fixed_direction="BUY", fixed_quality_score=80,
            direction="BUY", adaptive_quality_score=82,
            regime="bull", conflict=False,
            evidence=(),
        ),
    )
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda direction, candles, timeframe: _plan(),
    )
    candles = [
        {
            "timestamp": 0, "open": 101.0, "high": 102.0,
            "low": 100.0, "close": 101.0, "volume": 100.0,
        },
        {
            "timestamp": 900_000, "open": 102.0, "high": 103.0,
            "low": 100.0, "close": 101.5, "volume": 100.0,
        },
    ]
    signals = research.build_abcs_signals(
        "BTCUSDT", "15m", candles, live_price=100.5,
    )
    for signal in signals.values():
        assert signal.near_ready_score == 90
        assert len(signal.missing_conditions) == 2
        assert set(signal.missing_conditions) == {
            "directional_candle_not_confirmed",
            "close_not_inside_entry_zone",
        }
        assert signal.near_ready
        assert not signal.ready
        assert signal.readiness_score < 100


def test_ready_and_near_ready_are_separate_from_quality_score(monkeypatch):
    from types import SimpleNamespace

    import holm.research as research

    monkeypatch.setattr(
        research, "analyze_candles",
        lambda symbol, candles, threshold: SimpleNamespace(
            direction="BUY", score=91, status="ALERT_CANDIDATE"
        ),
    )
    monkeypatch.setattr(
        research, "evaluate_hybrid",
        lambda frames, **kwargs: SimpleNamespace(
            fixed_direction="BUY", fixed_quality_score=88,
            direction="BUY", adaptive_quality_score=93,
            regime="bull", conflict=False,
            evidence=(),
        ),
    )
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda direction, candles, timeframe: _plan(),
    )
    candles = [
        {
            "timestamp": 0, "open": 100.0, "high": 100.5,
            "low": 99.5, "close": 100.0, "volume": 100.0,
        },
        {
            "timestamp": 900_000, "open": 100.0, "high": 101.0,
            "low": 99.5, "close": 100.5, "volume": 100.0,
        },
    ]
    signals = research.build_abcs_signals(
        "BTCUSDT", "15m", candles, live_price=100.5,
    )
    assert signals["A"].quality_score == 91
    assert signals["C"].quality_score == 93
    assert signals["A"].ready and signals["C"].ready
    assert signals["A"].missing_conditions == ()
    assert not signals["A"].near_ready and not signals["C"].near_ready



def test_historical_readiness_matches_production_readiness_formula():
    from holm.analysis import Analysis
    from holm.research import _historical_readiness
    from holm.telegram_bot import _entry_readiness_score

    candles = [
        {
            "timestamp": 0, "open": 101.0, "high": 102.0,
            "low": 100.0, "close": 101.0, "volume": 100.0,
        },
        {
            "timestamp": 900_000, "open": 102.0, "high": 103.0,
            "low": 100.0, "close": 100.5, "volume": 100.0,
        },
    ]
    plan = _plan()
    live_price = 102.0
    analysis = Analysis(
        symbol="BTCUSDT", direction="BUY", score=80,
        quality="test", chart_data=candles, plan=plan,
        live_price=live_price,
    )
    production = _entry_readiness_score(
        analysis, "15m", now_ms=1_800_000,
    )
    historical, near_score, missing = _historical_readiness(
        candles, "BUY", plan, live_price,
    )
    assert historical == production == 65
    assert near_score == 0
    assert set(missing) == {
        "directional_candle_not_confirmed",
        "live_price_outside_entry_zone",
    }

def test_isolated_hybrid_ablation_skips_baseline_analysis(monkeypatch):
    from types import SimpleNamespace

    import holm.research as research

    def fail_baseline(*args, **kwargs):
        raise AssertionError("baseline analysis must be skipped for isolated ablations")

    monkeypatch.setattr(research, "analyze_candles", fail_baseline)
    monkeypatch.setattr(
        research, "evaluate_hybrid",
        lambda frames, **kwargs: SimpleNamespace(
            fixed_direction="BUY", fixed_quality_score=80,
            direction="BUY", adaptive_quality_score=82,
            regime="bull", conflict=False, evidence=(),
        ),
    )
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda direction, candles, timeframe: _plan(),
    )
    candles = [
        {
            "timestamp": 0, "open": 100.0, "high": 100.5,
            "low": 99.5, "close": 100.0, "volume": 100.0,
        },
        {
            "timestamp": 900_000, "open": 100.0, "high": 101.0,
            "low": 99.5, "close": 100.5, "volume": 100.0,
        },
    ]
    signals = research.build_abcs_signals(
        "BTCUSDT", "15m", candles, live_price=100.5,
        include_baseline=False,
    )
    assert set(signals) == {"B", "C"}

def test_replay_retains_signal_quality_metadata_for_diagnostics():
    trade = simulate_trade_path(
        [
            _bar(900_000, high=103, low=100),
            _bar(1_800_000, high=106, low=102),
        ],
        variant="B",
        symbol="BTCUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        direction="BUY",
        plan=_plan(),
        quality_score=87,
        readiness_score=100,
        plan_risk_reward=2.0,
    )
    assert trade.quality_score == 87
    assert trade.readiness_score == 100
    assert trade.plan_risk_reward == 2.0

