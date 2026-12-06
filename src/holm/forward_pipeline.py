from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from holm.forward_cycle import capture_window_start_boundaries, run_forward_cycle
from holm.forward_git_storage import (
    create_ledger_manifest,
    persist_ledger_to_git_branch,
    read_json_from_git_branch,
    restore_ledger_from_git_branch,
)
from holm.forward_ledger import append_events, read_ledger_events

FROZEN_CONFIG = {
    "variants": ["B", "D"],
    "timeframes": ["15m", "1h", "4h", "1d"],
    "min_quality_score": 75,
    "fee_bps_per_side": 5.0,
    "slippage_bps_per_side": 3.0,
    "outcome_horizon_bars": 500,
}


def _config_sha256() -> str:
    return hashlib.sha256(
        json.dumps(FROZEN_CONFIG, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _write_immutable_manifest(path: Path, manifest: dict[str, Any]) -> None:
    payload = (
        json.dumps(
            manifest, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ) + "\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError("run manifest is immutable and already differs")
        return
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temporary_path = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def _normalized_assignments(
    assignments: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    return {
        symbol.upper(): dict(assignment)
        for symbol, assignment in sorted(assignments.items())
    }


def run_cycle_and_persist(
    assignments: dict[str, dict[str, str]],
    *,
    observed_at: datetime,
    run_id: str,
    source_sha: str,
    repository: Path,
    ledger_path: Path,
    manifest_directory: Path,
    data_branch: str,
    client: httpx.Client | None = None,
    candle_limit: int = 500,
    max_workers: int = 8,
) -> dict[str, Any]:
    """Initialize a clean window, then restore, catch up, append, and persist cycles."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", run_id):
        raise ValueError("run_id must be a safe filename component")
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    normalized = _normalized_assignments(assignments)
    if not normalized:
        raise ValueError("at least one symbol assignment is required")

    restored = restore_ledger_from_git_branch(
        repository=repository,
        ledger_path=ledger_path,
        branch=data_branch,
    )
    prior_events = read_ledger_events(ledger_path)
    window_manifest = read_json_from_git_branch(
        repository=repository,
        branch=data_branch,
        destination="manifests/window-start.json",
    )
    config_sha256 = _config_sha256()

    if window_manifest is None:
        if restored.get("reason") != "storage branch does not exist" or prior_events:
            raise ValueError("existing data branch has no immutable window-start manifest")
        boundary_data = capture_window_start_boundaries(
            normalized,
            observed_at=observed_at,
            client=client,
            max_workers=max_workers,
        )
        boundary_metadata = {
            **boundary_data,
            "frozen_config": FROZEN_CONFIG,
            "frozen_config_sha256": config_sha256,
        }
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.touch(mode=0o600, exist_ok=True)
        start_manifest = create_ledger_manifest(
            ledger_path,
            run_id="window-start",
            source_sha=source_sha,
            observed_at=observed_at,
            metadata=boundary_metadata,
        )
        start_manifest_path = manifest_directory / "window-start.json"
        _write_immutable_manifest(start_manifest_path, start_manifest)
        persistence = persist_ledger_to_git_branch(
            repository=repository,
            ledger_path=ledger_path,
            manifest_path=start_manifest_path,
            branch=data_branch,
            manifest_destination="manifests/window-start.json",
        )
        return {
            "run_id": run_id,
            "initialized_window": True,
            "symbols_processed": len(normalized),
            "candidate_event_count": 0,
            "ledger_event_count": 0,
            "window_start_boundaries": boundary_data["boundaries"],
            "persistence": persistence,
        }

    window_metadata = window_manifest.get("metadata")
    if not isinstance(window_metadata, dict):
        raise ValueError("window-start manifest metadata is missing")
    if window_manifest.get("source_sha") != source_sha:
        raise ValueError("source SHA changed after forward window initialization")
    if window_metadata.get("frozen_config_sha256") != config_sha256:
        raise ValueError("frozen B/D configuration changed after window initialization")
    if window_metadata.get("scanner_assignments") != normalized:
        raise ValueError("scanner assignments changed after window initialization")
    if window_metadata.get("symbol_universe") != sorted(normalized):
        raise ValueError("symbol universe changed after window initialization")
    boundary_data = window_metadata.get("boundaries")
    if not isinstance(boundary_data, dict):
        raise ValueError("window-start boundaries are invalid")

    last_processed_ms: dict[str, dict[str, int]] = {}
    for symbol, timeframe_boundaries in boundary_data.items():
        if not isinstance(timeframe_boundaries, dict):
            raise ValueError(f"invalid window-start boundaries for {symbol}")
        last_processed_ms[symbol] = {
            timeframe: int(value["signal_candle_open_ms"])
            for timeframe, value in timeframe_boundaries.items()
        }
    for event in prior_events:
        if event.get("event_type") != "candidate":
            continue
        symbol = str(event["symbol"])
        timeframe = str(event["timeframe"])
        timestamp = int(event["signal_candle_open_ms"])
        last_processed_ms.setdefault(symbol, {})[timeframe] = max(
            timestamp, last_processed_ms.get(symbol, {}).get(timeframe, -1)
        )

    cycle = run_forward_cycle(
        normalized,
        observed_at=observed_at,
        run_id=run_id,
        source_sha=source_sha,
        client=client,
        candle_limit=candle_limit,
        max_workers=max_workers,
        last_processed_ms=last_processed_ms,
    )
    state = append_events(ledger_path, cycle["candidate_events"])
    manifest = create_ledger_manifest(
        ledger_path,
        run_id=run_id,
        source_sha=source_sha,
        observed_at=observed_at,
        metadata={
            "market": cycle["market"],
            "cutoff_ms": cycle["cutoff_ms"],
            "symbol_universe": sorted(normalized),
            "scanner_assignments": normalized,
            "timeframes": FROZEN_CONFIG["timeframes"],
            "frozen_config": FROZEN_CONFIG,
            "frozen_config_sha256": config_sha256,
            "window_start_manifest_sha256": hashlib.sha256(
                json.dumps(
                    window_manifest, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False,
                ).encode("utf-8")
            ).hexdigest(),
            "prior_processed_boundaries": last_processed_ms,
            "processed_boundaries": cycle["processed_boundaries"],
            "coverage": cycle["coverage"],
            "candidate_snapshot_hashes": {
                event["event_id"]: event["candle_snapshot_sha256"]
                for event in cycle["candidate_events"]
            },
        },
    )
    manifest_path = manifest_directory / f"{run_id}.json"
    _write_immutable_manifest(manifest_path, manifest)
    persistence = persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger_path,
        manifest_path=manifest_path,
        branch=data_branch,
        manifest_destination=f"manifests/{run_id}.json",
    )
    return {
        "run_id": run_id,
        "initialized_window": False,
        "symbols_processed": cycle["symbols_processed"],
        "candidate_event_count": len(cycle["candidate_events"]),
        "ledger_event_count": state["events"],
        "ledger_head_hash": state["head_hash"],
        "restored": restored,
        "window_start_boundaries": boundary_data,
        "processed_boundaries": cycle["processed_boundaries"],
        "persistence": persistence,
        "coverage": cycle["coverage"],
    }
