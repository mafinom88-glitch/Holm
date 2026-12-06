from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from holm import forward_pipeline


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repository(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    repository = tmp_path / "source"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
    _git(repository, "config", "user.name", "Test")
    _git(repository, "config", "user.email", "test@example.invalid")
    (repository / "README.md").write_text("pipeline test\n", encoding="utf-8")
    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "initial")
    _git(repository, "remote", "add", "origin", str(remote))
    _git(repository, "push", "-u", "origin", "main")
    return repository


def _fake_cycle(assignments, **kwargs):
    return {
        "symbols_processed": 1,
        "market": "BINANCE_USDM_FUTURES",
        "cutoff_ms": 1_000_000,
        "processed_boundaries": {"BTCUSDT": {"15m": 900_000}},
        "candidate_events": [
            {
                "event_id": "candidate-btc-15m-B",
                "event_type": "candidate",
                "symbol": "BTCUSDT",
                "variant": "B",
                "decision_state": "WAITING",
                "candle_snapshot_sha256": "a" * 64,
            },
            {
                "event_id": "candidate-btc-15m-D",
                "event_type": "candidate",
                "symbol": "BTCUSDT",
                "variant": "D",
                "decision_state": "WAITING",
                "candle_snapshot_sha256": "a" * 64,
            },
        ],
        "coverage": {"BTCUSDT": {"timeframes": ["15m", "1h", "4h", "1d"]}},
    }


def test_pipeline_restores_appends_and_persists_durable_cycle(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(forward_pipeline, "run_forward_cycle", _fake_cycle)
    repository = _repository(tmp_path)
    ledger = tmp_path / "state" / "events.jsonl"
    manifests = tmp_path / "state" / "manifests"
    arguments = {
        "assignments": {
            "BTCUSDT": {
                "scanner": "major_liquidity",
                "scanner_role": "major_liquidity",
            }
        },
        "observed_at": datetime(2026, 12, 6, tzinfo=UTC),
        "run_id": "run-1",
        "source_sha": "a" * 40,
        "repository": repository,
        "ledger_path": ledger,
        "manifest_directory": manifests,
        "data_branch": "forward-ledger-data",
        "client": None,
    }

    first = forward_pipeline.run_cycle_and_persist(**arguments)
    assert first["candidate_event_count"] == 2
    assert first["ledger_event_count"] == 2
    assert first["persistence"]["persisted"] is True

    expected = ledger.read_bytes()
    ledger.unlink()
    second = forward_pipeline.run_cycle_and_persist(**arguments)
    assert second["restored"]["restored"] is True
    assert second["ledger_event_count"] == 2
    assert second["persistence"]["persisted"] is False
    assert ledger.read_bytes() == expected


def test_pipeline_refuses_to_replace_an_existing_run_manifest(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(forward_pipeline, "run_forward_cycle", _fake_cycle)
    repository = _repository(tmp_path)
    arguments = {
        "assignments": {
            "BTCUSDT": {
                "scanner": "major_liquidity",
                "scanner_role": "major_liquidity",
            }
        },
        "observed_at": datetime(2026, 12, 6, tzinfo=UTC),
        "run_id": "immutable-run",
        "source_sha": "b" * 40,
        "repository": repository,
        "ledger_path": tmp_path / "state" / "events.jsonl",
        "manifest_directory": tmp_path / "state" / "manifests",
        "data_branch": "forward-ledger-data",
        "client": None,
    }
    forward_pipeline.run_cycle_and_persist(**arguments)
    arguments["observed_at"] = datetime(2026, 12, 7, tzinfo=UTC)
    with pytest.raises(ValueError, match="manifest is immutable"):
        forward_pipeline.run_cycle_and_persist(**arguments)
