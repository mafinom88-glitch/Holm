from __future__ import annotations

import json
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

def _ready_candidate():
    return {
        "event_id": "ready-candidate",
        "event_type": "candidate",
        "decision_state": "READY",
        "run_id": "run-ready",
        "source_sha": "a" * 40,
        "market": "BINANCE_USDM_FUTURES",
        "symbol": "BTCUSDT",
        "timeframe": "15m",
        "signal_candle_open_ms": 0,
        "variant": "B",
        "direction": "BUY",
        "scanner": "major_liquidity",
        "regime": "bull",
        "entry_low": 100.0,
        "entry_high": 101.0,
        "stop_loss": 98.0,
        "take_profit": 105.0,
        "risk_reward": 2.0,
        "quality_score": 91,
        "readiness_score": 100,
        "entry_observation_price": 100.5,
    }


def test_maturity_poll_records_outcome_only_after_closed_contiguous_exit(monkeypatch):
    bars = [
        {
            "timestamp": 900000, "close_time": 1799999,
            "open": 100.5, "high": 103.0, "low": 100.2,
            "close": 102.0, "volume": 10.0,
        },
        {
            "timestamp": 1800000, "close_time": 2699999,
            "open": 102.0, "high": 106.0, "low": 101.0,
            "close": 105.0, "volume": 10.0,
        },
    ]
    monkeypatch.setattr(
        forward_pipeline,
        "fetch_closed_klines",
        lambda *args, **kwargs: bars,
    )
    result = forward_pipeline.mature_pending_candidate_events(
        [_ready_candidate()],
        observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        max_bars=3,
    )
    assert result["evaluated_candidates"] == 1
    assert result["pending_candidates"] == 0
    assert len(result["outcomes"]) == 1
    assert result["outcomes"][0]["outcome"] == "WIN"


def test_maturity_poll_keeps_candidate_pending_before_first_future_bar_closes(monkeypatch):
    monkeypatch.setattr(
        forward_pipeline,
        "fetch_closed_klines",
        lambda *args, **kwargs: [],
    )
    result = forward_pipeline.mature_pending_candidate_events(
        [_ready_candidate()],
        observed_at=datetime.fromtimestamp(1_000_000 / 1000, tz=UTC),
        max_bars=3,
    )
    assert result["outcomes"] == []
    assert result["pending_candidates"] == 1


def test_maturity_poll_fails_closed_when_first_outcome_candle_is_missing(monkeypatch):
    monkeypatch.setattr(
        forward_pipeline,
        "fetch_closed_klines",
        lambda *args, **kwargs: [{
            "timestamp": 1_800_000,
            "close_time": 2_699_999,
            "open": 102.0, "high": 106.0, "low": 101.0,
            "close": 105.0, "volume": 10.0,
        }],
    )
    with pytest.raises(forward_pipeline.ForwardCycleError, match="missing outcome candle"):
        forward_pipeline.mature_pending_candidate_events(
            [_ready_candidate()],
            observed_at=datetime(2026, 12, 6, tzinfo=UTC),
            max_bars=3,
        )


def test_maturity_poll_skips_candidates_with_existing_outcome(monkeypatch):
    monkeypatch.setattr(
        forward_pipeline,
        "fetch_closed_klines",
        lambda *args, **kwargs: pytest.fail("matured candidate must not be fetched again"),
    )
    events = [
        _ready_candidate(),
        {
            "event_type": "outcome",
            "candidate_event_id": "ready-candidate",
            "event_id": "existing-outcome",
        },
    ]
    result = forward_pipeline.mature_pending_candidate_events(
        events,
        observed_at=datetime(2026, 12, 6, tzinfo=UTC),
    )
    assert result == {
        "outcomes": [],
        "evaluated_candidates": 0,
        "pending_candidates": 0,
    }

def test_end_to_end_pipeline_persists_and_resumes_matured_ready_outcome(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setattr(
        forward_pipeline, "capture_window_start_boundaries", _boundary_data
    )
    future_bars = [
        {
            "timestamp": 1_800_000, "close_time": 2_699_999,
            "open": 100.5, "high": 103.0, "low": 100.2,
            "close": 102.0, "volume": 10.0,
        },
        {
            "timestamp": 2_700_000, "close_time": 3_599_999,
            "open": 102.0, "high": 106.0, "low": 101.0,
            "close": 105.0, "volume": 10.0,
        },
    ]
    fetch_calls = []

    def fake_fetch(*args, **kwargs):
        fetch_calls.append(kwargs.get("start_ms"))
        return future_bars

    monkeypatch.setattr(forward_pipeline, "fetch_closed_klines", fake_fetch)

    def ready_cycle(assignments, **kwargs):
        prior = kwargs["last_processed_ms"]["BTCUSDT"]
        is_new = prior["15m"] < 900_000
        candidate = {
            "event_id": "ready-forward-candidate",
            "event_type": "candidate",
            "decision_state": "READY",
            "run_id": kwargs["run_id"],
            "source_sha": kwargs["source_sha"],
            "market": "BINANCE_USDM_FUTURES",
            "symbol": "BTCUSDT",
            "timeframe": "15m",
            "signal_candle_open_ms": 900_000,
            "variant": "B",
            "direction": "BUY",
            "scanner": "major_liquidity",
            "regime": "bull",
            "entry_low": 100.0,
            "entry_high": 101.0,
            "stop_loss": 98.0,
            "take_profit": 105.0,
            "risk_reward": 2.0,
            "quality_score": 91,
            "readiness_score": 100,
            "entry_observation_price": 100.5,
            "candle_snapshot_sha256": "b" * 64,
        }
        return {
            "symbols_processed": 1,
            "market": "BINANCE_USDM_FUTURES",
            "cutoff_ms": 4_000_000,
            "processed_boundaries": {
                "BTCUSDT": {
                    "15m": 900_000 if is_new else prior["15m"],
                    "1h": prior["1h"],
                    "4h": prior["4h"],
                    "1d": prior["1d"],
                }
            },
            "candidate_events": [candidate] if is_new else [],
            "coverage": {"BTCUSDT": {"timeframes": ["15m", "1h", "4h", "1d"]}},
        }

    monkeypatch.setattr(forward_pipeline, "run_forward_cycle", ready_cycle)
    repository = _repository(tmp_path)
    arguments = _arguments(repository, tmp_path)
    forward_pipeline.run_cycle_and_persist(**arguments)

    first = forward_pipeline.run_cycle_and_persist(**arguments)
    assert first["candidate_event_count"] == 1
    assert first["matured_outcome_count"] == 1
    assert first["ledger_event_count"] == 2
    assert fetch_calls == [1_800_000]

    expected = arguments["ledger_path"].read_bytes()
    arguments["ledger_path"].unlink()
    arguments["run_id"] = "ready-resume"
    arguments["observed_at"] = datetime(2026, 12, 6, 0, 5, tzinfo=UTC)
    monkeypatch.setattr(
        forward_pipeline,
        "fetch_closed_klines",
        lambda *args, **kwargs: pytest.fail("already matured outcome must not be fetched"),
    )
    resumed = forward_pipeline.run_cycle_and_persist(**arguments)
    assert resumed["restored"]["restored"] is True
    assert resumed["candidate_event_count"] == 0
    assert resumed["matured_outcome_count"] == 0
    assert resumed["ledger_event_count"] == 2
    assert arguments["ledger_path"].read_bytes() == expected

def test_scheduled_pipeline_requires_existing_window_and_never_initializes(
    monkeypatch, tmp_path: Path
):
    monkeypatch.setattr(
        forward_pipeline,
        "capture_window_start_boundaries",
        lambda *args, **kwargs: pytest.fail("scheduled runs must not initialize a window"),
    )
    repository = _repository(tmp_path)
    arguments = _arguments(repository, tmp_path)
    arguments["require_existing_window"] = True

    with pytest.raises(ValueError, match="requires an initialized window"):
        forward_pipeline.run_cycle_and_persist(**arguments)

    assert not arguments["ledger_path"].exists()


def test_outcome_only_pipeline_matures_existing_ready_candidates_without_scanning(
    monkeypatch, tmp_path: Path
):
    ledger_path = tmp_path / "state" / "events.jsonl"
    manifest_dir = tmp_path / "state" / "manifests"
    candidate = _ready_candidate()
    from holm.forward_ledger import append_events, read_ledger_events

    append_events(ledger_path, [candidate])
    source_sha = "a" * 40
    window_manifest = {
        "source_sha": source_sha,
        "metadata": {
            "frozen_config_sha256": forward_pipeline._config_sha256(),
        },
    }
    monkeypatch.setattr(
        forward_pipeline,
        "restore_ledger_from_git_branch",
        lambda **kwargs: {"restored": True, "events": 1},
    )
    monkeypatch.setattr(
        forward_pipeline,
        "read_json_from_git_branch",
        lambda **kwargs: (
            window_manifest
            if kwargs["destination"] == "manifests/window-start.json"
            else None
        ),
    )
    outcome = {
        "event_id": "outcome-ready-candidate",
        "event_type": "outcome",
        "candidate_event_id": candidate["event_id"],
        "outcome": "WIN",
        "bars_held": 2,
    }
    monkeypatch.setattr(
        forward_pipeline,
        "mature_pending_candidate_events",
        lambda events, **kwargs: {
            "outcomes": [outcome],
            "evaluated_candidates": 1,
            "pending_candidates": 0,
        },
    )
    monkeypatch.setattr(
        forward_pipeline,
        "run_forward_cycle",
        lambda *args, **kwargs: pytest.fail("outcome-only must never run scanners"),
    )
    persisted = {}
    monkeypatch.setattr(
        forward_pipeline,
        "persist_ledger_to_git_branch",
        lambda **kwargs: persisted.update(kwargs) or {
            "persisted": True, "branch": kwargs["branch"]
        },
    )

    result = forward_pipeline.run_outcome_only_and_persist(
        observed_at=datetime(2026, 12, 20, tzinfo=UTC),
        run_id="outcome-only-1",
        source_sha=source_sha,
        repository=tmp_path,
        ledger_path=ledger_path,
        manifest_directory=manifest_dir,
        data_branch="forward-ledger-data",
    )

    events = read_ledger_events(ledger_path)
    assert result["mode"] == "OUTCOME_ONLY"
    assert result["candidate_event_count"] == 0
    assert result["scanner_execution"] is False
    assert result["matured_outcome_count"] == 1
    assert [event["event_type"] for event in events] == ["candidate", "outcome"]
    assert result["completed"] is True
    assert persisted["manifest_destination"] == "manifests/outcome-only-complete.json"
    manifest = json.loads((manifest_dir / "outcome-only-complete.json").read_text())
    assert manifest["metadata"]["candidate_generation_enabled"] is False
    assert manifest["metadata"]["scanner_execution_enabled"] is False


def test_outcome_only_refuses_missing_or_mismatched_window(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        forward_pipeline,
        "restore_ledger_from_git_branch",
        lambda **kwargs: {"restored": True, "events": 0},
    )
    monkeypatch.setattr(
        forward_pipeline,
        "read_json_from_git_branch",
        lambda **kwargs: {"source_sha": "b" * 40, "metadata": {}},
    )
    with pytest.raises(ValueError, match="frozen source SHA"):
        forward_pipeline.run_outcome_only_and_persist(
            observed_at=datetime(2026, 12, 20, tzinfo=UTC),
            run_id="outcome-only-2",
            source_sha="a" * 40,
            repository=tmp_path,
            ledger_path=tmp_path / "events.jsonl",
            manifest_directory=tmp_path / "manifests",
            data_branch="forward-ledger-data",
        )
