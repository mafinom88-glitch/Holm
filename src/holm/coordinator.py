from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any


def _plan_fingerprint(plan: dict[str, Any] | None) -> tuple[Any, ...] | None:
    if not plan:
        return None
    try:
        return (
            round(float(plan["entry_low"]), 8),
            round(float(plan["entry_high"]), 8),
            round(float(plan["stop_loss"]), 8),
            round(float(plan["take_profit"]), 8),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def coordinate_hybrid_results(
    analyses: Iterable[Any],
    *,
    candidate_quality_floor: int = 75,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Centralize scanner outputs; conflicts are hard holds, never score-averaged away."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for analysis in analyses:
        symbol = str(getattr(analysis, "symbol", "")).upper()
        scanner = getattr(analysis, "scanner_engine", None) or "unknown"
        frames = getattr(analysis, "timeframe_analyses", {}) or {}
        for timeframe, frame in frames.items():
            hybrid = getattr(frame, "hybrid_result", None)
            if not symbol or not isinstance(hybrid, dict):
                continue
            direction = str(hybrid.get("direction", "NEUTRAL")).upper()
            score = int(hybrid.get("adaptive_quality_score", 0) or 0)
            grouped[(symbol, str(timeframe))].append({
                "scanner": scanner,
                "direction": direction,
                "quality_score": score,
                "fixed_quality_score": int(hybrid.get("fixed_quality_score", 0) or 0),
                "regime": str(hybrid.get("regime", "unknown")),
                "family_conflict": bool(hybrid.get("conflict", False)),
                "plan_fingerprint": _plan_fingerprint(getattr(frame, "plan", None)),
                "evidence": hybrid.get("evidence", ()),
            })

    coordinated: dict[tuple[str, str], dict[str, Any]] = {}
    for key, candidates in grouped.items():
        strong_directions = {
            item["direction"] for item in candidates
            if item["direction"] in {"BUY", "SELL"}
            and item["quality_score"] >= candidate_quality_floor
        }
        hard_conflict = (
            any(item["family_conflict"] for item in candidates)
            or len(strong_directions) > 1
        )
        unique: dict[tuple[Any, ...], dict[str, Any]] = {}
        for item in candidates:
            fingerprint = (
                item["direction"],
                item["plan_fingerprint"],
            )
            previous = unique.get(fingerprint)
            if previous is None or item["quality_score"] > previous["quality_score"]:
                unique[fingerprint] = item
        distinct = list(unique.values())
        directional = [
            item for item in distinct
            if item["direction"] in {"BUY", "SELL"}
        ]
        selected = max(
            directional or distinct,
            key=lambda item: item["quality_score"],
            default=None,
        )
        if hard_conflict:
            status = "HOLD_CONFLICT"
            selected_direction = "NEUTRAL"
        elif selected and selected["direction"] in {"BUY", "SELL"}:
            status = (
                "CANDIDATE"
                if selected["quality_score"] >= candidate_quality_floor
                else "WATCH"
            )
            selected_direction = selected["direction"]
        else:
            status = "NO_DIRECTION"
            selected_direction = "NEUTRAL"
        coordinated[key] = {
            "symbol": key[0],
            "timeframe": key[1],
            "status": status,
            "direction": selected_direction,
            "adaptive_quality_score": selected["quality_score"] if selected else 0,
            "fixed_quality_score": selected["fixed_quality_score"] if selected else 0,
            "regime": selected["regime"] if selected else "unknown",
            "scanner_engines": sorted({item["scanner"] for item in candidates}),
            "source_count": len(candidates),
            "unique_opportunity_count": len(distinct),
            "duplicate_count": len(candidates) - len(distinct),
            "conflict_directions": sorted(strong_directions),
            "readiness_score": None,
            "lifecycle": "NEW",
        }
    return coordinated
