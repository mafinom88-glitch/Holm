from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from holm.forward_git_storage import (
    create_ledger_manifest,
    persist_ledger_to_git_branch,
    restore_ledger_from_git_branch,
)
from holm.forward_ledger import append_events, verify_ledger


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _git_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    repository = tmp_path / "source"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
    _git(repository, "config", "user.name", "Test")
    _git(repository, "config", "user.email", "test@example.invalid")
    (repository / "README.md").write_text("test repository\n", encoding="utf-8")
    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "initial")
    _git(repository, "remote", "add", "origin", str(remote))
    _git(repository, "push", "-u", "origin", "main")
    return repository, remote


def _write_manifest(ledger: Path, manifest_path: Path, run_id: str) -> None:
    manifest = create_ledger_manifest(
        ledger,
        run_id=run_id,
        source_sha="a" * 40,
        observed_at=datetime(2026, 12, 6, tzinfo=UTC),
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")


def test_git_storage_persists_and_resumes_append_only_ledger(tmp_path: Path):
    repository, remote = _git_repo(tmp_path)
    ledger = tmp_path / "events.jsonl"
    manifest = tmp_path / "run.json"
    append_events(ledger, [{"event_id": "event-1", "state": "READY"}])
    _write_manifest(ledger, manifest, "run-1")

    first = persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-1.json",
    )
    assert first["persisted"] is True

    append_events(ledger, [{"event_id": "event-2", "state": "WAITING"}])
    _write_manifest(ledger, manifest, "run-2")
    second = persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-2.json",
    )
    assert second["persisted"] is True

    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", str(remote), str(checkout)], check=True, capture_output=True)
    _git(checkout, "fetch", "origin", "forward-ledger-data")
    _git(checkout, "checkout", "-b", "forward-ledger-data", "origin/forward-ledger-data")
    stored_ledger = checkout / "ledger/events.jsonl"
    assert stored_ledger.read_bytes() == ledger.read_bytes()
    assert verify_ledger(stored_ledger)["events"] == 2
    assert (checkout / "manifests/run-1.json").is_file()
    assert (checkout / "manifests/run-2.json").is_file()


def test_git_storage_rejects_rewritten_history(tmp_path: Path):
    repository, _ = _git_repo(tmp_path)
    ledger = tmp_path / "events.jsonl"
    manifest = tmp_path / "run.json"
    append_events(ledger, [{"event_id": "original"}])
    _write_manifest(ledger, manifest, "run-1")
    persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-1.json",
    )

    rewritten = tmp_path / "rewritten.jsonl"
    append_events(rewritten, [{"event_id": "different-history"}])
    _write_manifest(rewritten, manifest, "run-2")
    with pytest.raises(ValueError, match="append-only extension"):
        persist_ledger_to_git_branch(
            repository=repository,
            ledger_path=rewritten,
            manifest_path=manifest,
            branch="forward-ledger-data",
            manifest_destination="manifests/run-2.json",
        )


def test_manifest_requires_verified_ledger_and_aware_timestamp(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    append_events(ledger, [{"event_id": "a"}])
    with pytest.raises(ValueError, match="timezone-aware"):
        create_ledger_manifest(
            ledger,
            run_id="run",
            source_sha="a" * 40,
            observed_at=datetime(2026, 12, 6),
        )

def test_restore_recovers_ledger_from_remote_data_branch(tmp_path: Path):
    repository, _ = _git_repo(tmp_path)
    ledger = tmp_path / "events.jsonl"
    manifest = tmp_path / "run.json"
    append_events(ledger, [{"event_id": "remote-event"}])
    _write_manifest(ledger, manifest, "run-remote")
    persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-remote.json",
    )
    expected = ledger.read_bytes()
    ledger.unlink()

    restored = restore_ledger_from_git_branch(
        repository=repository,
        ledger_path=ledger,
        branch="forward-ledger-data",
    )
    assert restored["restored"] is True
    assert restored["events"] == 1
    assert ledger.read_bytes() == expected


def test_restore_preserves_valid_local_unpushed_append_tail(tmp_path: Path):
    repository, _ = _git_repo(tmp_path)
    ledger = tmp_path / "events.jsonl"
    manifest = tmp_path / "run.json"
    append_events(ledger, [{"event_id": "remote-event"}])
    _write_manifest(ledger, manifest, "run-remote")
    persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-remote.json",
    )
    append_events(ledger, [{"event_id": "local-tail"}])
    expected = ledger.read_bytes()

    restored = restore_ledger_from_git_branch(
        repository=repository,
        ledger_path=ledger,
        branch="forward-ledger-data",
    )
    assert restored["restored"] is False
    assert "unpushed append-only tail" in restored["reason"]
    assert ledger.read_bytes() == expected
    assert verify_ledger(ledger)["events"] == 2


def test_restore_rejects_divergent_local_and_remote_history(tmp_path: Path):
    repository, _ = _git_repo(tmp_path)
    remote_ledger = tmp_path / "remote-events.jsonl"
    manifest = tmp_path / "run.json"
    append_events(remote_ledger, [{"event_id": "remote-event"}])
    _write_manifest(remote_ledger, manifest, "run-remote")
    persist_ledger_to_git_branch(
        repository=repository,
        ledger_path=remote_ledger,
        manifest_path=manifest,
        branch="forward-ledger-data",
        manifest_destination="manifests/run-remote.json",
    )

    local_ledger = tmp_path / "local-events.jsonl"
    append_events(local_ledger, [{"event_id": "different-local-event"}])
    with pytest.raises(ValueError, match="divergent histories"):
        restore_ledger_from_git_branch(
            repository=repository,
            ledger_path=local_ledger,
            branch="forward-ledger-data",
        )
