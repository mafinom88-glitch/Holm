from __future__ import annotations

from datetime import UTC, datetime

from holm.forward_validation import (
    apply_variant_cooldowns,
    build_candidate_events,
    candle_snapshot_hash,
    mature_candidate_outcome,
)


def _signal(*, regime="bull", ready=True):
    from types import SimpleNamespace

    return SimpleNamespace(
        variant="B",
        direction="BUY",
        quality_score=91,
        readiness_score=100 if ready else 80,
        near_ready=not ready,
        ready=ready,
        regime=regime,
        plan={
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 98.0, "take_profit": 105.0, "risk_reward": 2.0,
        } if ready else None,
    )

def _candles():
    return {"15m": [
        {"timestamp": 0, "close_time": 899999, "open": 100.0, "high": 102.0,
         "low": 99.0, "close": 101.0, "volume": 12.0},
    ]}


def _events(regime="bull", ready=True):
    return build_candidate_events(
        symbol="BTCUSDT", timeframe="15m", signal_candle_open_ms=0,
        observed_at=datetime(2026, 12, 6, tzinfo=UTC), run_id="test-run",
        source_sha="d" * 40, scanner="major_liquidity",
        candles=_candles(), fixed_b_signal=_signal(regime=regime, ready=ready),
    )


def test_b_and_d_use_identical_point_in_time_candle_snapshot():
    events = _events()
    assert [event["variant"] for event in events] == ["B", "D"]
    assert events[0]["candle_snapshot_sha256"] == events[1]["candle_snapshot_sha256"]
    assert events[0]["decision_state"] == events[1]["decision_state"] == "READY"


def test_d_high_volatility_filter_is_recorded_not_traded():
    events = _events(regime="high_volatility")
    assert events[0]["decision_state"] == "READY"
    assert events[1]["decision_state"] == "FILTERED_BY_D"
    assert events[1]["reason"] == "D high_volatility abstention"


def test_waiting_candidate_is_not_matured_as_a_trade():
    event = _events(ready=False)[0]
    assert event["decision_state"] == "WAITING"
    assert mature_candidate_outcome(
        event, [], observed_at=datetime(2026, 12, 6, tzinfo=UTC)
    ) is None


def test_ready_candidate_stays_pending_until_exit_or_full_horizon():
    event = _events()[0]
    one_bar = [{
        "timestamp": 900000, "open": 100.5, "high": 103.0, "low": 100.2,
        "close": 102.0, "volume": 10.0,
    }]
    assert mature_candidate_outcome(
        event, one_bar, observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        max_bars=3,
    ) is None


def test_stop_target_exit_matures_and_costs_are_recorded():
    event = _events()[0]
    bars = [
        {"timestamp": 900000, "open": 100.5, "high": 103.0, "low": 100.2,
         "close": 102.0, "volume": 10.0},
        {"timestamp": 1800000, "open": 102.0, "high": 106.0, "low": 101.0,
         "close": 105.0, "volume": 10.0},
    ]
    outcome = mature_candidate_outcome(
        event, bars, observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        max_bars=3,
    )
    assert outcome is not None
    assert outcome["outcome"] == "WIN"
    assert outcome["fee_bps_per_side"] == 5.0
    assert outcome["slippage_bps_per_side"] == 3.0
    assert outcome["candidate_event_id"] == event["event_id"]


def test_snapshot_hash_changes_when_any_input_candle_changes():
    before = candle_snapshot_hash(_candles())
    changed = _candles()
    changed["15m"][0]["close"] = 100.5
    assert candle_snapshot_hash(changed) != before


def test_naive_observation_timestamp_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="timezone-aware"):
        build_candidate_events(
            symbol="BTCUSDT", timeframe="15m", signal_candle_open_ms=0,
            observed_at=datetime(2026, 12, 6), run_id="test-run",
            source_sha="d" * 40, scanner="major_liquidity",
            candles=_candles(), fixed_b_signal=_signal(),
        )


def test_future_candle_is_rejected_from_signal_snapshot():
    import pytest

    candles = _candles()
    candles["15m"].append({
        "timestamp": 900000, "close_time": 1799999, "open": 101.0,
        "high": 103.0, "low": 100.0, "close": 102.0, "volume": 9.0,
    })
    with pytest.raises(ValueError, match="future candle"):
        build_candidate_events(
            symbol="BTCUSDT", timeframe="15m", signal_candle_open_ms=0,
            observed_at=datetime(2026, 12, 6, tzinfo=UTC), run_id="test-run",
            source_sha="d" * 40, scanner="major_liquidity",
            candles=candles, fixed_b_signal=_signal(),
        )

def test_outcome_does_not_jump_over_missing_future_candles():
    event = _events()[0]
    bars = [
        {
            "timestamp": 900000, "open": 100.5, "high": 103.0,
            "low": 100.2, "close": 102.0, "volume": 10.0,
        },
        {
            "timestamp": 2700000, "open": 102.0, "high": 106.0,
            "low": 101.0, "close": 105.0, "volume": 10.0,
        },
    ]
    assert mature_candidate_outcome(
        event, bars, observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        max_bars=2,
    ) is None


def test_outcome_rejects_duplicate_future_candle_timestamps():
    import pytest

    event = _events()[0]
    bar = {
        "timestamp": 900000, "open": 100.5, "high": 103.0,
        "low": 100.2, "close": 102.0, "volume": 10.0,
    }
    with pytest.raises(ValueError, match="duplicate future candle"):
        mature_candidate_outcome(
            event, [bar, dict(bar)], observed_at=datetime(2026, 12, 6, tzinfo=UTC),
            max_bars=2,
        )


def test_outcome_rejects_candle_not_closed_at_observation_cutoff():
    import pytest

    event = _events()[0]
    bar = {
        "timestamp": 900000, "close_time": 9_999_999,
        "open": 100.5, "high": 103.0, "low": 100.2,
        "close": 102.0, "volume": 10.0,
    }
    with pytest.raises(ValueError, match="unclosed outcome candle"):
        mature_candidate_outcome(
            event, [bar], observed_at=datetime.fromtimestamp(1_000_000 / 1000, tz=UTC),
            max_bars=2,
        )

def test_maturity_rejects_next_bar_open_that_differs_from_recorded_entry():
    import pytest

    event = _events()[0]
    event["entry_observation_price"] = 100.75
    bars = [{
        "timestamp": 900000, "open": 100.5, "high": 103.0,
        "low": 100.2, "close": 102.0, "volume": 10.0,
    }]
    with pytest.raises(ValueError, match="does not match recorded entry"):
        mature_candidate_outcome(
            event, bars, observed_at=datetime(2026, 12, 6, tzinfo=UTC),
            max_bars=2,
        )

def test_snapshot_hash_binds_order_flow_provenance_and_quote_volume():
    candles = _candles()
    flow = {
        "15m": {
            "delta": 2.0, "total_volume": 3.0, "vwap": 100.2,
            "poc": 100.0, "trade_count": 2, "complete": True,
        }
    }
    baseline = candle_snapshot_hash(
        candles,
        order_flow=flow,
        order_flow_source_sha256="a" * 64,
        quote_volume_usdt=1200.0,
    )
    changed_flow = candle_snapshot_hash(
        candles,
        order_flow={**flow, "15m": {**flow["15m"], "delta": 1.0}},
        order_flow_source_sha256="a" * 64,
        quote_volume_usdt=1200.0,
    )
    changed_quote_volume = candle_snapshot_hash(
        candles,
        order_flow=flow,
        order_flow_source_sha256="a" * 64,
        quote_volume_usdt=1300.0,
    )
    assert baseline != changed_flow
    assert baseline != changed_quote_volume


def test_candidate_events_persist_order_flow_status_hash_and_quote_volume():
    events = build_candidate_events(
        symbol="BTCUSDT",
        timeframe="15m",
        signal_candle_open_ms=0,
        observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        run_id="flow-test",
        source_sha="d" * 40,
        scanner="major_liquidity",
        candles=_candles(),
        fixed_b_signal=_signal(),
        entry_observation_price=100.5,
        order_flow={
            "15m": {
                "delta": 2.0, "total_volume": 3.0, "vwap": 100.2,
                "poc": 100.0, "trade_count": 2, "complete": True,
            }
        },
        order_flow_source_sha256="a" * 64,
        order_flow_status="COMPLETE",
        quote_volume_usdt=1200.0,
    )
    assert events[0]["order_flow_status"] == "COMPLETE"
    assert events[0]["order_flow_source_sha256"] == "a" * 64
    assert events[0]["quote_volume_usdt"] == 1200.0
    assert events[0]["order_flow"]["15m"]["trade_count"] == 2

def test_unresolved_ready_trade_blocks_only_its_own_variant():
    prior = _events()
    new_events = []
    for event in prior:
        current = dict(event)
        current["signal_candle_open_ms"] = 900000
        current["event_id"] = current["event_id"] + "-next"
        new_events.append(current)

    result = apply_variant_cooldowns(new_events, prior)

    assert [event["decision_state"] for event in result] == [
        "COOLDOWN_BLOCKED", "COOLDOWN_BLOCKED"
    ]
    assert all(event["cooldown_until_ms"] is None for event in result)
    assert all("unresolved" in event["reason"] for event in result)


def test_matured_variant_cooldown_ends_at_signal_plus_bars_held():
    prior = _events()
    b_candidate, d_candidate = prior
    b_outcome = {
        "event_type": "outcome",
        "candidate_event_id": b_candidate["event_id"],
        "bars_held": 2,
    }
    new_events = []
    for event in prior:
        current = dict(event)
        current["signal_candle_open_ms"] = 1_800_000
        current["event_id"] = current["event_id"] + "-next"
        new_events.append(current)

    result = apply_variant_cooldowns(new_events, [*prior, b_outcome])

    assert result[0]["decision_state"] == "READY"
    assert result[1]["decision_state"] == "COOLDOWN_BLOCKED"
    assert result[1]["cooldown_until_ms"] is None
    assert "unresolved" in result[1]["reason"]


def test_matured_cooldown_allows_signal_at_exact_next_allowed_bar():
    prior = _events()
    b_candidate = prior[0]
    outcome = {
        "event_type": "outcome",
        "candidate_event_id": b_candidate["event_id"],
        "bars_held": 2,
    }
    new_event = dict(b_candidate)
    new_event["signal_candle_open_ms"] = 1_800_000
    new_event["event_id"] = "next-b-signal"

    result = apply_variant_cooldowns([new_event], [b_candidate, outcome])

    assert result[0]["decision_state"] == "READY"
    assert "cooldown_until_ms" not in result[0]


def test_waiting_candidates_do_not_start_trade_cooldowns():
    waiting = _events(ready=False)
    new_event = dict(waiting[0])
    new_event["signal_candle_open_ms"] = 900000
    new_event["event_id"] = "next-waiting-signal"

    result = apply_variant_cooldowns([new_event], waiting)

    assert result[0]["decision_state"] == "WAITING"
