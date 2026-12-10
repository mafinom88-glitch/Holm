from holm.shadow_validation import validation_errors
from scripts.run_specialist_shadow_validation import summarize


def test_shadow_runner_rejects_insufficient_closed_bars():
    records = [
        {"symbol": "BTCUSDT", "timeframe": "15m", "data_status": "OK"},
        {"symbol": "BTCUSDT", "timeframe": "1h", "data_status": "INSUFFICIENT_CLOSED_BARS"},
    ]

    errors = validation_errors(records, expected_snapshots=2)

    assert len(errors) == 1
    assert "INSUFFICIENT_CLOSED_BARS" in errors[0]


def test_shadow_runner_rejects_fetch_errors_and_missing_status():
    records = [
        {"symbol": "ETHUSDT", "timeframe": "4h", "data_status": "FETCH_ERROR"},
        {"symbol": "ETHUSDT", "timeframe": "1d"},
    ]

    errors = validation_errors(records, expected_snapshots=2)

    assert len(errors) == 1
    assert "FETCH_ERROR" in errors[0]
    assert "MISSING_STATUS" in errors[0]


def test_shadow_runner_rejects_incomplete_snapshot_matrix():
    errors = validation_errors(
        [{"symbol": "BTCUSDT", "timeframe": "15m", "data_status": "OK"}],
        expected_snapshots=2,
    )

    assert len(errors) == 1
    assert "expected 2, got 1" in errors[0]


def test_shadow_runner_accepts_only_complete_data_qualified_matrix():
    records = [
        {"symbol": "BTCUSDT", "timeframe": "15m", "data_status": "OK"},
        {"symbol": "BTCUSDT", "timeframe": "1h", "data_status": "OK"},
    ]

    assert validation_errors(records, expected_snapshots=2) == []

def test_shadow_summary_counts_primary_direction_conflicts_separately():
    records = [
        {
            "audit": {
                "observed_count": 2,
                "abstained_count": 4,
                "directional_conflict": False,
                "primary_direction_conflict": True,
                "primary_direction_conflicts": [
                    {"specialist": "order_flow", "direction": "SELL"}
                ],
                "specialists": [
                    {"name": "order_flow", "status": "OBSERVED"},
                    {"name": "market_structure", "status": "ABSTAIN"},
                ],
            },
            "data_status": "OK",
            "analysis": {"status": "NO_SIGNAL"},
            "plan_status": "NO_DIRECTION",
            "order_flow": {"status": "COMPLETE"},
        }
    ]

    summary = summarize(records)

    assert summary["directional_conflict_snapshots"] == 0
    assert summary["primary_direction_conflict_snapshots"] == 1
    assert summary["primary_direction_conflict_count"] == 1
    assert summary["primary_conflicts_by_specialist"] == {"order_flow": 1}
    assert summary["validation_scope"] == "DATA_COVERAGE_ONLY_NOT_PROFITABILITY_VALIDATION"
    assert summary["strategy_validation"] == "NOT_PERFORMED"

