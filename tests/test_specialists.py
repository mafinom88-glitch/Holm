from __future__ import annotations

from holm.specialists import (
    auction_volume_specialist,
    audit_specialists,
    ict_liquidity_specialist,
    order_flow_specialist,
    risk_plan_specialist,
    structure_specialist,
    volatility_regime_specialist,
)


def _candles(count: int = 60) -> list[dict[str, float]]:
    return [
        {
            "open": 99.5,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 100.0,
        }
        for _ in range(count)
    ]


def test_structure_specialist_requires_confirmed_close_outside_prior_range():
    rows = _candles()
    rows[-1].update(open=100.0, high=103.0, low=100.0, close=102.0)
    result = structure_specialist(rows)
    assert result.status == "OBSERVED"
    assert result.direction == "BUY"
    assert result.evidence == "close_broke_prior_20_bar_high"


def test_structure_specialist_abstains_on_missing_or_invalid_data():
    assert structure_specialist([]).status == "ABSTAIN"
    rows = _candles()
    rows[-1]["close"] = float("nan")
    assert structure_specialist(rows).status == "ABSTAIN"


def test_ict_specialist_requires_displacement_and_fvg():
    rows = _candles()
    rows[-3].update(high=100.0, low=99.0)
    rows[-2].update(open=100.0, close=104.0, high=105.0, low=100.0)
    rows[-1].update(open=104.0, close=105.0, high=106.0, low=102.0)
    result = ict_liquidity_specialist(rows)
    assert result.status == "OBSERVED"
    assert result.direction == "BUY"


def test_ict_specialist_abstains_without_displacement():
    assert ict_liquidity_specialist(_candles()).status == "ABSTAIN"


def test_auction_volume_requires_expansion_and_close_location():
    rows = _candles()
    rows[-1].update(open=100.0, high=105.0, low=99.0, close=104.5, volume=200.0)
    result = auction_volume_specialist(rows)
    assert result.status == "OBSERVED"
    assert result.direction == "BUY"


def test_auction_volume_abstains_without_volume_expansion():
    assert auction_volume_specialist(_candles()).status == "ABSTAIN"


def test_order_flow_missing_or_incomplete_is_abstention():
    assert order_flow_specialist(None).status == "ABSTAIN"
    assert order_flow_specialist(
        {"complete": False, "delta": 20, "total_volume": 100}
    ).status == "ABSTAIN"


def test_order_flow_requires_complete_aggregate_and_directional_delta():
    result = order_flow_specialist(
        {"complete": True, "delta": 20.0, "total_volume": 100.0}
    )
    assert result.status == "OBSERVED"
    assert result.direction == "BUY"


def test_volatility_specialist_is_regime_only_and_never_directional():
    rows = _candles()
    rows[-14:] = [
        {**row, "high": 110.0, "low": 90.0}
        for row in rows[-14:]
    ]
    result = volatility_regime_specialist(rows)
    assert result.status == "OBSERVED"
    assert result.direction == "NEUTRAL"
    assert result.evidence == "high_volatility"


def test_risk_specialist_validates_geometry_and_rr():
    plan = {
        "entry_low": 100.0, "entry_high": 101.0,
        "stop_loss": 99.0, "take_profit": 104.0,
        "risk_reward": 3.0,
    }
    assert risk_plan_specialist("BUY", plan).status == "OBSERVED"
    assert risk_plan_specialist("SELL", plan).status == "ABSTAIN"
    assert risk_plan_specialist("BUY", None).status == "ABSTAIN"


def test_shadow_audit_reports_conflict_without_changing_signal_policy():
    rows = _candles()
    rows[-1].update(open=100.0, high=103.0, low=100.0, close=102.0, volume=200.0)
    audit = audit_specialists(
        rows,
        order_flow={"complete": True, "delta": -20.0, "total_volume": 100.0},
    )
    assert audit["mode"] == "SHADOW_ONLY"
    assert audit["directional_conflict"] is True
    assert audit["changes_signal_score"] is False
    assert audit["changes_signal_eligibility"] is False

def test_order_flow_rejects_impossible_delta_magnitude():
    result = order_flow_specialist(
        {"complete": True, "delta": 150.0, "total_volume": 100.0}
    )
    assert result.status == "ABSTAIN"


def test_risk_specialist_rejects_non_finite_declared_rr():
    plan = {
        "entry_low": 100.0, "entry_high": 101.0,
        "stop_loss": 99.0, "take_profit": 104.0,
        "risk_reward": float("nan"),
    }
    assert risk_plan_specialist("BUY", plan).status == "ABSTAIN"

def test_shadow_audit_flags_specialist_against_primary_analysis_direction():
    audit = audit_specialists(
        _candles(),
        direction="BUY",
        order_flow={"complete": True, "delta": -20.0, "total_volume": 100.0},
    )

    assert audit["primary_direction"] == "BUY"
    assert audit["primary_direction_conflict"] is True
    assert audit["primary_direction_conflicts"] == [
        {"specialist": "order_flow", "direction": "SELL"}
    ]
    assert audit["changes_signal_score"] is False
    assert audit["changes_signal_eligibility"] is False


def test_shadow_audit_does_not_compare_specialists_when_primary_is_neutral():
    audit = audit_specialists(
        _candles(),
        direction="NEUTRAL",
        order_flow={"complete": True, "delta": -20.0, "total_volume": 100.0},
    )

    assert audit["primary_direction"] == "NEUTRAL"
    assert audit["primary_direction_conflict"] is False
    assert audit["primary_direction_conflicts"] == []

