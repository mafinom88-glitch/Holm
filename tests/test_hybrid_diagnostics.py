from holm.hybrid import FAMILY_WEIGHTS, StrategyEvidence
from holm.hybrid_diagnostics import diagnose_evidence


def test_diagnostics_report_family_contributions_without_changing_inputs():
    evidence = [
        StrategyEvidence("bos", "structure", "1h", "BUY", 0.8, 0.9, "confirmed break"),
        StrategyEvidence("trend", "structure", "1h", "BUY", 0.6, 0.5, "trend"),
        StrategyEvidence(
            "delta", "order_flow", "15m", "SELL", 0.7, 0.8,
            "negative trade delta", source="aggregate_trades",
        ),
    ]
    before = tuple(evidence)

    result = diagnose_evidence(
        evidence,
        FAMILY_WEIGHTS["default"],
        ["4h:true_order_flow_not_fetched"],
    )

    assert tuple(evidence) == before
    assert result["family_breakdown"]["structure"]["evidence_count"] == 2
    assert result["family_breakdown"]["order_flow"]["signed_score"] == -0.7
    assert result["source_counts"]["aggregate_trades"] == 1
    assert result["timeframe_counts"]["15m"] == 1
    assert result["expected_family_count"] == 7
    assert result["observed_family_count"] == 2
    assert result["family_coverage_ratio"] == round(2 / 7, 6)
    assert result["unavailable"] == ["4h:true_order_flow_not_fetched"]


def test_diagnostics_ignore_neutral_and_low_confidence_votes_like_hybrid_scorer():
    evidence = [
        StrategyEvidence("neutral", "structure", "1h", "NEUTRAL", 1.0, 1.0, "neutral"),
        StrategyEvidence("weak", "smc", "1h", "BUY", 0.9, 0.39, "below threshold"),
    ]

    result = diagnose_evidence(evidence, FAMILY_WEIGHTS["default"])

    assert result["family_scores"] == {}
    assert result["weighted_directional_score"] == 0.0
    assert result["observed_family_count"] == 0
    assert result["source_counts"] == {"ohlcv": 2}
