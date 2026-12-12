from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _event_hash(event: dict[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_hash"}
    return hashlib.sha256(_canonical(payload)).hexdigest()


def verify_ledger(path: Path) -> dict[str, Any]:
    previous = GENESIS_HASH
    seen: set[str] = set()
    count = 0
    if not path.exists():
        return {"events": 0, "head_hash": previous, "event_ids": seen}
    with path.open("rb") as handle:
        for line_number, raw in enumerate(handle, start=1):
            if not raw.endswith(b"\n"):
                raise ValueError(f"incomplete ledger line: {line_number}")
            try:
                event = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid ledger line: {line_number}") from exc
            if not isinstance(event, dict):
                raise ValueError(f"ledger event must be an object: {line_number}")
            event_id = event.get("event_id")
            if not isinstance(event_id, str) or not event_id:
                raise ValueError(f"missing event_id: {line_number}")
            if event_id in seen:
                raise ValueError(f"duplicate event_id: {event_id}")
            if event.get("previous_hash") != previous:
                raise ValueError(f"broken hash chain: {line_number}")
            expected = _event_hash(event)
            if event.get("event_hash") != expected:
                raise ValueError(f"event hash mismatch: {line_number}")
            previous = expected
            seen.add(event_id)
            count += 1
    return {"events": count, "head_hash": previous, "event_ids": seen}


def append_events(path: Path, events: list[dict[str, Any]]) -> dict[str, Any]:
    """Append immutable events to a hash-chained JSONL ledger under an OS lock."""
    if not events:
        return verify_ledger(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with lock_path.open("a+b") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        state = verify_ledger(path)
        previous = state["head_hash"]
        seen = state["event_ids"]
        existing_payloads: dict[str, dict[str, Any]] = {}
        if path.exists():
            for raw in path.read_bytes().splitlines():
                stored = json.loads(raw)
                existing_payloads[stored["event_id"]] = {
                    key: value for key, value in stored.items()
                    if key not in {"previous_hash", "event_hash"}
                }
        prepared: list[bytes] = []
        for source in events:
            if not isinstance(source, dict):
                raise ValueError("each event must be an object")
            event = dict(source)
            event_id = event.get("event_id")
            if not isinstance(event_id, str) or not event_id:
                raise ValueError("each event requires a non-empty event_id")
            if "previous_hash" in event or "event_hash" in event:
                raise ValueError("hash fields are ledger-managed")
            if event_id in seen:
                if _canonical(event) != _canonical(existing_payloads[event_id]):
                    raise ValueError(f"duplicate event_id with different payload: {event_id}")
                continue
            event["previous_hash"] = previous
            event["event_hash"] = _event_hash(event)
            previous = event["event_hash"]
            seen.add(event_id)
            existing_payloads[event_id] = {
                key: value for key, value in event.items()
                if key not in {"previous_hash", "event_hash"}
            }
            prepared.append(_canonical(event) + b"\n")
        if not prepared:
            return state
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            with os.fdopen(descriptor, "ab", closefd=True) as handle:
                for record in prepared:
                    handle.write(record)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            raise
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
    return verify_ledger(path)

def read_ledger_events(path: Path) -> list[dict[str, Any]]:
    """Return verified ledger events in append order."""
    verify_ledger(path)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]
