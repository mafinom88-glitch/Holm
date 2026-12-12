from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import gettempdir

import httpx

from holm.forward_cycle import default_forward_assignments
from holm.forward_pipeline import run_cycle_and_persist, run_outcome_only_and_persist


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run one manually confirmed, research-only Holm forward-validation cycle"
    )
    parser.add_argument("--confirm-public-data-only", required=True)
    parser.add_argument("--data-branch", default="forward-ledger-data")
    parser.add_argument("--require-existing-window", action="store_true")
    parser.add_argument("--outcome-only", action="store_true")
    args = parser.parse_args()

    if args.confirm_public_data_only.lower() != "true":
        parser.error("explicit public-data-only confirmation is required")
    if os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("this runner is restricted to the manually gated GitHub Actions workflow")

    workspace = Path(os.environ["GITHUB_WORKSPACE"])
    source_sha = os.environ["HOLM_SOURCE_SHA"]
    run_id = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    observed_at = datetime.now(UTC)
    state_dir_value = os.environ.get("HOLM_FORWARD_STATE_DIR")
    state_dir = Path(state_dir_value) if state_dir_value else (
        Path(gettempdir()) / f"holm-forward-validation-{run_id}" / args.data_branch
    )
    with httpx.Client(
        timeout=20.0,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
    ) as client:
        common = {
            "observed_at": observed_at,
            "run_id": run_id,
            "source_sha": source_sha,
            "repository": workspace,
            "ledger_path": state_dir / "events.jsonl",
            "manifest_directory": state_dir / "manifests",
            "data_branch": args.data_branch,
            "client": client,
        }
        if args.outcome_only:
            result = run_outcome_only_and_persist(**common)
        else:
            assignments = default_forward_assignments()
            result = run_cycle_and_persist(
                assignments,
                **common,
                candle_limit=500,
                max_workers=8,
                require_existing_window=args.require_existing_window,
            )
    print(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
