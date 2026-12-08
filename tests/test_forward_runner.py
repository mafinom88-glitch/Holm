from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from holm import forward_runner


def _candles(count=40):
    return {
        "15m": [
            {
                "timestamp": index * 900_000,
                "close_time": index * 900_000 + 899_999,
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 10.0,
            }
            for index in range(count)
        ]
    }


def test_forward_runner_calls_frozen_b_signal_and_builds_paired_events(monkeypatch):
    seen = {}
    fixed = SimpleNamespace(
        variant="B",
        regime="normal",
        plan=None,
        ready=False,
        near_ready=False,
        direction="BUY",
        quality_score=82,
        readiness_score=0,
    )

    def fake_signals(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"B": fixed}

    monkeypatch.setattr(forward_runner, "_strategy_evidence", lambda *args: ([], [], "normal"))
    monkeypatch.setattr(
        forward_runner,
        "evaluate_hybrid",
        lambda *args, **kwargs: SimpleNamespace(
            evidence=(), weights={}, unavailable=(), regime="normal",
            scanner_role="major_liquidity", direction="BUY", conflict=False,
            adaptive_quality_score=71, fixed_quality_score=70,
        ),
    )
    monkeypatch.setattr(
        forward_runner, "diagnose_evidence",
        lambda *args: {"family_coverage_ratio": 0.0, "family_breakdown": {}},
    )
    monkeypatch.setattr(forward_runner, "build_abcs_signals", fake_signals)

    events = forward_runner.evaluate_forward_snapshot(
        symbol="BTCUSDT",
        timeframe="15m",
        candles=_candles(),
        live_price=101.5,
        observed_at=datetime.fromtimestamp((39 * 900_000 + 899_999) / 1000, tz=UTC),
        run_id="test-run",
        source_sha="abc123",
        scanner="major_liquidity",
        scanner_role="major_liquidity",
    )

    assert [event["variant"] for event in events] == ["B", "D"]
    assert events[0]["candle_snapshot_sha256"] == events[1]["candle_snapshot_sha256"]
    assert events[0]["entry_observation_price"] == 101.5
    assert events[1]["entry_observation_price"] == 101.5
    assert events[0]["hybrid_diagnostics"]["adaptive"]["family_coverage_ratio"] == 0.0
    assert events[0]["hybrid_diagnostics"]["fixed"]["family_coverage_ratio"] == 0.0
    assert events[0]["hybrid_diagnostics"]["fixed_quality_score"] == 70
    assert events[0]["hybrid_diagnostics"]["adaptive_quality_score"] == 71
    assert events[0]["hybrid_diagnostics"] == events[1]["hybrid_diagnostics"]
    assert seen["kwargs"]["live_price"] == 101.5
    assert seen["kwargs"]["scanner_role"] == "major_liquidity"
    assert seen["args"][2][-1]["timestamp"] == 39 * 900_000


def test_forward_runner_rejects_future_context_before_signal_generation(monkeypatch):
    monkeypatch.setattr(
        forward_runner,
        "build_abcs_signals",
        lambda *args, **kwargs: pytest.fail("signal engine must not see future candles"),
    )
    candles = _candles()
    candles["15m"].append({
        "timestamp": 40 * 900_000,
        "close_time": 40 * 900_000 + 899_999,
        "open": 100.0, "high": 102.0, "low": 99.0,
        "close": 101.0, "volume": 10.0,
    })
    with pytest.raises(ValueError, match="future candle"):
        forward_runner.evaluate_forward_snapshot(
            symbol="BTCUSDT",
            timeframe="15m",
            candles=candles,
            live_price=101.0,
            observed_at=datetime.fromtimestamp((39 * 900_000 + 899_999) / 1000, tz=UTC),
            run_id="test-run",
            source_sha="abc123",
            scanner="major_liquidity",
            scanner_role="major_liquidity",
        )

def test_forward_runner_rejects_context_closed_after_signal_even_if_before_observation(monkeypatch):
    monkeypatch.setattr(
        forward_runner,
        "build_abcs_signals",
        lambda *args, **kwargs: pytest.fail("later context candle must not reach signal engine"),
    )
    candles = _candles()
    candles["1h"] = [{
        "timestamp": 36_000_000,
        "close_time": 39_599_999,
        "open": 100.0,
        "high": 102.0,
        "low": 99.0,
        "close": 101.0,
        "volume": 10.0,
    }]
    observed_at = datetime.fromtimestamp(39_599_999 / 1000, tz=UTC)
    with pytest.raises(ValueError, match="future candle"):
        forward_runner.evaluate_forward_snapshot(
            symbol="BTCUSDT",
            timeframe="15m",
            candles=candles,
            live_price=101.0,
            observed_at=observed_at,
            run_id="test-run",
            source_sha="abc123",
            scanner="major_liquidity",
            scanner_role="major_liquidity",
        )

def test_point_in_time_context_trims_later_higher_timeframe_candles():
    candles = _candles(count=120)
    candles["1h"] = [
        {
            "timestamp": index * 3_600_000,
            "close_time": index * 3_600_000 + 3_599_999,
            "open": 100.0, "high": 102.0, "low": 99.0,
            "close": 101.0, "volume": 10.0,
        }
        for index in range(30)
    ] + [{
        "timestamp": 108_000_000,
        "close_time": 111_599_999,
        "open": 101.0, "high": 103.0, "low": 100.0,
        "close": 102.0, "volume": 11.0,
    }]
    context = forward_runner.point_in_time_context(candles, "15m")
    assert [row["timestamp"] for row in context["1h"]] == [
        index * 3_600_000 for index in range(30)
    ]
    assert context["15m"][-1]["timestamp"] == 119 * 900_000


def test_point_in_time_context_omits_higher_timeframe_without_point_in_time_history():
    candles = _candles()
    candles["4h"] = [{
        "timestamp": 36_000_000,
        "close_time": 50_399_999,
        "open": 100.0, "high": 102.0, "low": 99.0,
        "close": 101.0, "volume": 10.0,
    }]
    context = forward_runner.point_in_time_context(candles, "15m")
    assert "4h" not in context
    assert context["15m"][-1]["timestamp"] == 39 * 900_000


def test_forward_runner_distinguishes_empty_trade_window_from_missing_flow():
    evidence = (
        [],
        [
            "15m:true_order_flow_not_fetched",
            "1h:true_order_flow_not_fetched",
        ],
        "normal",
    )

    items, unavailable, regime = forward_runner._label_order_flow_availability(
        evidence, "NO_TRADES"
    )

    assert items == []
    assert regime == "normal"
    assert "15m:true_order_flow_no_trades" in unavailable
    assert "15m:true_order_flow_not_fetched" not in unavailable
    assert "1h:true_order_flow_not_fetched" in unavailable
