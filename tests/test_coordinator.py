from holm.analysis import Analysis
from holm.coordinator import coordinate_hybrid_results


def _analysis(scanner, direction, score, *, conflict=False, plan=None):
    frame = Analysis(
        symbol="BTCUSDT",
        direction=direction,
        score=score,
        quality="experimental",
        plan=plan or {
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 98.0, "take_profit": 105.0,
        },
        hybrid_result={
            "direction": direction,
            "adaptive_quality_score": score,
            "fixed_quality_score": score - 2,
            "regime": "bull",
            "conflict": conflict,
            "evidence": [],
        },
    )
    result = Analysis(
        symbol="BTCUSDT", direction=direction, score=score,
        quality="experimental", timeframe_analyses={"1h": frame},
        scanner_engine=scanner,
    )
    return result


def test_coordinator_deduplicates_same_opportunity_and_keeps_best_quality():
    coordinated = coordinate_hybrid_results([
        _analysis("major_liquidity", "BUY", 88),
        _analysis("discovery_03", "BUY", 91),
    ])
    result = coordinated[("BTCUSDT", "1h")]
    assert result["status"] == "CANDIDATE"
    assert result["direction"] == "BUY"
    assert result["adaptive_quality_score"] == 91
    assert result["source_count"] == 2
    assert result["unique_opportunity_count"] == 1
    assert result["duplicate_count"] == 1
    assert result["readiness_score"] is None


def test_coordinator_hard_holds_opposing_strong_directions():
    coordinated = coordinate_hybrid_results([
        _analysis("major_liquidity", "BUY", 94),
        _analysis("high_volatility", "SELL", 92),
    ])
    result = coordinated[("BTCUSDT", "1h")]
    assert result["status"] == "HOLD_CONFLICT"
    assert result["direction"] == "NEUTRAL"
    assert result["conflict_directions"] == ["BUY", "SELL"]


def test_coordinator_never_averages_away_internal_family_conflict():
    coordinated = coordinate_hybrid_results([
        _analysis("major_liquidity", "BUY", 96, conflict=True),
    ])
    assert coordinated[("BTCUSDT", "1h")]["status"] == "HOLD_CONFLICT"
