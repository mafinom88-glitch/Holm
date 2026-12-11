from __future__ import annotations

from typing import Any


def validation_errors(
    records: list[dict[str, Any]], expected_snapshots: int
) -> list[str]:
    errors: list[str] = []
    if len(records) != expected_snapshots:
        errors.append(
            f"incomplete snapshot matrix: expected {expected_snapshots}, got {len(records)}"
        )
    invalid = [
        f"{record.get('symbol', '?')}:{record.get('timeframe', '?')}="
        f"{record.get('data_status', 'MISSING_STATUS')}"
        for record in records
        if record.get("data_status") != "OK"
    ]
    if invalid:
        errors.append("non-OK data snapshots: " + ", ".join(invalid))
    return errors
