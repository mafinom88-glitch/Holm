from __future__ import annotations

import runpy


def _namespace():
    return runpy.run_path("scripts/run_specialist_shadow_validation.py")


def test_shadow_plan_diagnostic_runs_for_direction_below_production_gate():
    namespace = _namespace()
    calls = []

    def fake_builder(direction, candles, timeframe):
        calls.append((direction, timeframe))
        return {"entry_low": 100.0}

    # Functions retain the globals dictionary created by runpy; update that
    # dictionary rather than the separate mapping returned by run_path.
    namespace["build_shadow_diagnostic_plan"].__globals__["build_trade_plan"] = fake_builder
    result = namespace["build_shadow_diagnostic_plan"]("BUY", [{"close": 100.0}], "1h")

    assert result == {"entry_low": 100.0}
    assert calls == [("BUY", "1h")]


def test_shadow_plan_diagnostic_does_not_build_for_neutral_direction():
    namespace = _namespace()
    calls = []

    def fake_builder(*args):
        calls.append(args)
        raise AssertionError("neutral direction must not invoke the plan builder")

    namespace["build_shadow_diagnostic_plan"].__globals__["build_trade_plan"] = fake_builder
    result = namespace["build_shadow_diagnostic_plan"]("NEUTRAL", [], "15m")

    assert result is None
    assert calls == []


def test_shadow_summary_counts_specialist_abstention_reasons():
    summarize = _namespace()["summarize"]
    record = {
        "analysis": {"status": "NO_SIGNAL"},
        "plan_status": "NO_STRUCTURAL_PLAN",
        "order_flow": {"status": "COMPLETE"},
        "audit": {
            "observed_count": 1,
            "abstained_count": 1,
            "directional_conflict": False,
            "specialists": [
                {
                    "name": "market_structure",
                    "status": "ABSTAIN",
                    "evidence": "no_confirmed_20_bar_range_break",
                },
                {
                    "name": "order_flow",
                    "status": "OBSERVED",
                    "evidence": "positive_aggressive_volume_delta",
                },
            ],
        },
        "data_status": "OK",
    }

    summary = summarize([record])

    assert summary["specialist_abstention_reasons"] == {
        "market_structure": {"no_confirmed_20_bar_range_break": 1}
    }
    assert summary["order_flow_status_counts"] == {"COMPLETE": 1}
}
