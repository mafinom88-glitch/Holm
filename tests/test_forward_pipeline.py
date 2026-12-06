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


def _boundary_data(assignments, **kwargs):
    return {
        "market": "BINANCE_USDM_FUTURES",
        "observed_at_utc": kwargs["observed_at"].isoformat(),
        "cutoff_ms": 1_000_000,
        "symbol_universe": ["BTCUSDT"],
        "scanner_assignments": {
            "BTCUSDT": {
                "scanner": "major_liquidity",
                "scanner_role": "major_liquidity",
            }
        },
        "timeframes": ["15m", "1h", "4h", "1d"],
        "boundaries": {
            "BTCUSDT": {
                timeframe: {
                    "signal_candle_open_ms": 0,
                    "signal_candle_close_ms": 899_999,
                }
                for timeframe in ("15m", "1h", "4h", "1d")
            }
        },
    }


def _fake_cycle(assignments, **kwargs):
    prior = kwargs["last_processed_ms"]["BTCUSDT"]
    new_signal = prior["15m"] < 900_000
    events = [
        {
            "event_id": f"candidate-btc-15m-{variant}",
            "event_type": "candidate",
            "symbol": "BTCUSDT",
            "timeframe": "15m",
            "signal_candle_open_ms": 900_000,
            "variant": variant,
            "decision_state": "WAITING",
            "candle_snapshot_sha256": "a" * 64,
        }
        for variant in ("B", "D")
    ] if new_signal else []
    return {
        "symbols_processed": 1,
        "market": "BINANCE_USDM_FUTURES",
        "cutoff_ms": 2_000_000,
        "processed_boundaries": {
            "BTCUSDT": {
                "15m": 900_000 if new_signal else prior["15m"],
                "1h": prior["1h"],
                "4h": prior["4h"],
                "1d": prior["1d"],
            }
        },
        "candidate_events": events,
        "coverage": {"BTCUSDT": {"timeframes": ["15m", "1h", "4h", "1d"]}},
    }


def _arguments(repository: Path, tmp_path: Path) -> dict:
    return {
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
        "ledger_path": tmp_path / "state" / "events.jsonl",
        "manifest_directory": tmp_path / "state" / "manifests",
        "data_branch": "forward-ledger-data",
        "client": None,
    }


def test_pipeline_initializes_window_then_restores_catches_up_and_persists(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setattr(
        forward_pipeline, "capture_window_start_boundaries", _boundary_data
    )
    monkeypatch.setattr(forward_pipeline, "run_forward_cycle", _fake_cycle)
    repository = _repository(tmp_path)
    arguments = _arguments(repository, tmp_path)

    initialized = forward_pipeline.run_cycle_and_persist(**arguments)
    assert initialized["initialized_window"] is True
    assert initialized["candidate_event_count"] == 0
    assert initialized["persistence"]["persisted"] is True

    first_cycle = forward_pipeline.run_cycle_and_persist(**arguments)
    assert first_cycle["initialized_window"] is False
    assert first_cycle["candidate_event_count"] == 2
    assert first_cycle["ledger_event_count"] == 2
    assert first_cycle["persistence"]["persisted"] is True

    expected = arguments["ledger_path"].read_bytes()
    arguments["ledger_path"].unlink()
    arguments["run_id"] = "run-2"
    arguments["observed_at"] = datetime(2026, 12, 6, 0, 5, tzinfo=UTC)
    resumed = forward_pipeline.run_cycle_and_persist(**arguments)
    assert resumed["restored"]["restored"] is True
    assert resumed["candidate_event_count"] == 0
    assert resumed["ledger_event_count"] == 2
    assert arguments["ledger_path"].read_bytes() == expected


def test_pipeline_refuses_to_replace_an_existing_run_manifest(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        forward_pipeline, "capture_window_start_boundaries", _boundary_data
    )
    monkeypatch.setattr(forward_pipeline, "run_forward_cycle", _fake_cycle)
    repository = _repository(tmp_path)
    arguments = _arguments(repository, tmp_path)
    forward_pipeline.run_cycle_and_persist(**arguments)
    forward_pipeline.run_cycle_and_persist(**arguments)
    arguments["observed_at"] = datetime(2026, 12, 7, tzinfo=UTC)
    with pytest.raises(ValueError, match="manifest is immutable"):
        forward_pipeline.run_cycle_and_persist(**arguments)
