from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from holm.forward_ledger import append_events, read_ledger_events, verify_ledger


def test_append_and_resume_preserve_hash_chain(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    first = append_events(ledger, [{"event_id": "a", "state": "READY"}])
    second = append_events(ledger, [{"event_id": "b", "state": "WAITING"}])
    verified = verify_ledger(ledger)
    assert first["events"] == 1
    assert second["events"] == verified["events"] == 2
    assert second["head_hash"] == verified["head_hash"]
    assert verified["event_ids"] == {"a", "b"}


def test_duplicate_event_ids_fail_without_mutating_ledger(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    append_events(ledger, [{"event_id": "a", "state": "READY"}])
    original = ledger.read_bytes()
    with pytest.raises(ValueError, match="duplicate event_id with different payload"):
        append_events(ledger, [{"event_id": "a", "state": "LOSS"}])
    assert ledger.read_bytes() == original


def test_tampering_is_detected(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    append_events(ledger, [{"event_id": "a", "state": "READY"}])
    row = json.loads(ledger.read_text().splitlines()[0])
    row["state"] = "LOSS"
    ledger.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError, match="event hash mismatch"):
        verify_ledger(ledger)


def test_incomplete_tail_fails_closed(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    ledger.write_bytes(b'{"event_id":"partial"}')
    with pytest.raises(ValueError, match="incomplete ledger line"):
        verify_ledger(ledger)


def test_hash_fields_cannot_be_supplied_by_callers(tmp_path: Path):
    with pytest.raises(ValueError, match="hash fields are ledger-managed"):
        append_events(
            tmp_path / "events.jsonl",
            [{"event_id": "a", "previous_hash": "forged"}],
        )


def test_concurrent_appends_are_serialized(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    batches = [[{"event_id": f"event-{index}"}] for index in range(12)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda batch: append_events(ledger, batch), batches))
    verified = verify_ledger(ledger)
    assert verified["events"] == 12
    assert len(verified["event_ids"]) == 12

def test_replaying_identical_events_is_idempotent(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    event = {"event_id": "retry-safe", "state": "READY"}
    first = append_events(ledger, [event])
    original = ledger.read_bytes()
    second = append_events(ledger, [event, event])
    assert second["events"] == first["events"] == 1
    assert ledger.read_bytes() == original

def test_read_ledger_events_returns_verified_append_order(tmp_path: Path):
    ledger = tmp_path / "events.jsonl"
    append_events(
        ledger,
        [{"event_id": "first"}, {"event_id": "second"}],
    )
    events = read_ledger_events(ledger)
    assert [event["event_id"] for event in events] == ["first", "second"]
    assert verify_ledger(ledger)["events"] == 2
