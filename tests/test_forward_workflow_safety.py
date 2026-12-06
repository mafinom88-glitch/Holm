from pathlib import Path


def test_forward_validation_workflow_is_manual_serialized_and_time_bounded():
    workflow = Path(".github/workflows/forward-validation-cycle.yml").read_text(
        encoding="utf-8"
    )
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
    assert "permissions:\n  contents: write" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "timeout-minutes: 120" in workflow
    assert "scripts/run_forward_validation_cycle.py" in workflow
    assert "confirm_public_data_only" in workflow


def test_forward_cli_refuses_to_run_outside_github_actions(monkeypatch):
    import runpy
    import sys

    import pytest

    monkeypatch.setattr(
        sys, "argv",
        ["run_forward_validation_cycle.py", "--confirm-public-data-only", "true"],
    )
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    runner_main = runpy.run_path(
        "scripts/run_forward_validation_cycle.py"
    )["main"]
    with pytest.raises(SystemExit) as error:
        runner_main()
    assert error.value.code == 2
