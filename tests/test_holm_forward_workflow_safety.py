from pathlib import Path


def test_holm_forward_workflow_tracks_expired_window_until_outcomes_complete():
    workflow = Path(".github/workflows/holm-forward-validation.yml").read_text(
        encoding="utf-8"
    )
    assert "timeout-minutes: 120" in workflow
    assert "expired: ${{ steps.check.outputs.expired }}" in workflow
    assert "completed: ${{ steps.check.outputs.completed }}" in workflow
    assert "manifests/outcome-only-complete.json" in workflow
    assert "OUTCOME_ONLY:" in workflow
    assert "--outcome-only" in workflow
    assert "HOLM_CODE_SHA:" in workflow
    assert "HOLM_SOURCE_SHA:" in workflow
    assert 'test "$ACTUAL_SHA" = "$HOLM_CODE_SHA"' in workflow
    assert 'HOLM_SOURCE_SHA="$HOLM_SOURCE_SHA"' in workflow
