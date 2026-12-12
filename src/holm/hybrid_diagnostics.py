from __future__ import annotations

from collections import Counter
from typing import Any

from holm.hybrid import StrategyEvidence


def diagnose_evidence(
    evidence: list[StrategyEvidence] | tuple[StrategyEvidence, ...],
    weights: dict[str, float],
    unavailable: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return transparent evidence coverage and weighted family diagnostics.

    This is deliberately observational: it does not alter signal direction,
    quality scoring, thresholds, or candidate eligibility.
    """
    family_values: dict[str, list[tuple[float, float]]] = {}
    source_counts: Counter[str] = Counter()
    timeframe_counts: Counter[str] = Counter()

    for item in evidence:
        source_counts[item.source] += 1
        timeframe_counts[item.timeframe] += 1
        if item.direction not in {"BUY", "SELL"} or item.confidence < 0.4:
            continue
        signed = item.strength if item.direction == "BUY" else -item.strength
        family_values.setdefault(item.family, []).append((signed, item.confidence))

    family_scores: dict[str, float] = {}
    family_breakdown: dict[str, dict[str, float | int]] = {}
    weighted_total = 0.0
    total_weight = 0.0

    for family in sorted(family_values):
        values = family_values[family]
        confidence_total = sum(confidence for _, confidence in values)
        score = (
            sum(value * confidence for value, confidence in values)
            / confidence_total
        )
        weight = float(weights.get(family, 1.0))
        contribution = score * weight
        family_scores[family] = round(score, 6)
        family_breakdown[family] = {
            "evidence_count": len(values),
            "mean_confidence": round(confidence_total / len(values), 6),
            "weight": round(weight, 6),
            "signed_score": round(score, 6),
            "weighted_contribution": round(contribution, 6),
        }
        weighted_total += contribution
        total_weight += weight

    expected_families = {name for name, weight in weights.items() if weight > 0}
    observed_families = set(family_scores)
    coverage = (
        len(observed_families & expected_families) / len(expected_families)
        if expected_families else 0.0
    )

    return {
        "family_breakdown": family_breakdown,
        "family_scores": family_scores,
        "weighted_directional_score": round(
            weighted_total / total_weight if total_weight else 0.0, 6
        ),
        "observed_family_count": len(observed_families),
        "expected_family_count": len(expected_families),
        "family_coverage_ratio": round(coverage, 6),
        "source_counts": dict(sorted(source_counts.items())),
        "timeframe_counts": dict(sorted(timeframe_counts.items())),
        "unavailable": sorted(set(str(item) for item in unavailable)),
    }
