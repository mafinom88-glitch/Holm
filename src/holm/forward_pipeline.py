from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from holm.forward_cycle import run_forward_cycle
from holm.forward_git_storage import (
    create_ledger_manifest,
    persist_ledger_to_git_branch,
    restore_ledger_from_git_branch,
)
from holm.forward_ledger import append_events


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
    """Restore, collect, append, manifest, and persist one research-only cycle."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", run_id):
        raise ValueError("run_id must be a safe filename component")
    restored = restore_ledger_from_git_branch(
        repository=repository,
        ledger_path=ledger_path,
        branch=data_branch,
    )
    cycle = run_forward_cycle(
        assignments,
        observed_at=observed_at,
        run_id=run_id,
        source_sha=source_sha,
        client=client,
        candle_limit=candle_limit,
        max_workers=max_workers,
    )
    state = append_events(ledger_path, cycle["candidate_events"])
    manifest = create_ledger_manifest(
        ledger_path,
        run_id=run_id,
        source_sha=source_sha,
        observed_at=observed_at,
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
        "symbols_processed": cycle["symbols_processed"],
        "candidate_event_count": len(cycle["candidate_events"]),
        "ledger_event_count": state["events"],
        "ledger_head_hash": state["head_hash"],
        "restored": restored,
        "persistence": persistence,
        "coverage": cycle["coverage"],
    }
