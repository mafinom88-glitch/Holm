from __future__ import annotations

from types import SimpleNamespace

from holm import research


def _hybrid(*, score=70, conflict=False):
    return SimpleNamespace(
        fixed_direction="BUY",
        fixed_quality_score=score,
        direction="BUY",
        adaptive_quality_score=score,
        conflict=conflict,
        regime="bull",
        evidence=[],
    )


def _candles():
    return [{
        "timestamp": 0,
        "open": 100.0,
        "high": 102.0,
        "low": 99.0,
        "close": 101.0,
        "volume": 10.0,
    }]


def test_quality_below_minimum_is_reported_without_building_plan(monkeypatch):
    monkeypatch.setattr(research, "evaluate_hybrid", lambda *args, **kwargs: _hybrid())
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("plan gate bypassed")),
    )

    signal = research.build_abcs_signals(
        "BTCUSDT", "15m", _candles(), min_quality_score=75,
        live_price=100.5, include_baseline=False,
    )["B"]

    assert signal.plan is None
    assert signal.decision_reason == "quality_below_minimum"


def test_strategy_conflict_is_reported_before_plan_creation(monkeypatch):
    monkeypatch.setattr(
        research, "evaluate_hybrid",
        lambda *args, **kwargs: _hybrid(score=90, conflict=True),
    )
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("conflicted plan built")),
    )

    signal = research.build_abcs_signals(
        "BTCUSDT", "15m", _candles(), min_quality_score=75,
        live_price=100.5, include_baseline=False,
    )["B"]

    assert signal.plan is None
    assert signal.decision_reason == "strategy_conflict"


def test_low_risk_reward_plan_is_rejected_with_explicit_reason(monkeypatch):
    monkeypatch.setattr(
        research, "evaluate_hybrid",
        lambda *args, **kwargs: _hybrid(score=90),
    )
    monkeypatch.setattr(
        research, "build_trade_plan",
        lambda *args, **kwargs: {
            "entry_low": 100.0,
            "entry_high": 101.0,
            "stop_loss": 98.0,
            "take_profit": 102.0,
            "risk_reward": 1.0,
        },
    )

    signal = research.build_abcs_signals(
        "BTCUSDT", "15m", _candles(), min_quality_score=75,
        live_price=100.5, include_baseline=False,
    )["B"]

    assert signal.plan is None
    assert signal.decision_reason == "risk_reward_below_minimum"
