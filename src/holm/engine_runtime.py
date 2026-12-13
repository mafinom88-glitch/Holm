from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EngineSpec:
    name: str
    role: str


ENGINE_SPECS = (
    EngineSpec("coordinator", "Central task allocation, synchronization and final dispatch"),
    EngineSpec("major_liquidity", "Dedicated established high-liquidity markets"),
    EngineSpec("high_volatility", "Dedicated high-volatility market discovery"),
    *(EngineSpec(f"discovery_{index:02d}", "Rotating market discovery")
      for index in range(1, 8)),
    EngineSpec("trend_validator", "Multi-timeframe trend evidence validation"),
    EngineSpec("ict_validator", "ICT, FVG and liquidity evidence validation"),
    EngineSpec("risk_validator", "Entry geometry and risk/reward validation"),
    EngineSpec("waiting_rechecker", "Recheck persisted near-complete opportunities"),
    EngineSpec("quality_monitor", "Quality, duplicate and delivery observability"),
    EngineSpec("self_healing", "Runtime diagnosis and bounded safe recovery"),
)

ENGINE_NAMES = tuple(spec.name for spec in ENGINE_SPECS)


class EngineRegistry:
    """In-process health and workload counters for Holm's coordinated engines."""

    def __init__(self) -> None:
        self._created_at = time.time()
        self._state: dict[str, dict[str, Any]] = {
            spec.name: {
                "role": spec.role,
                "status": "idle",
                "active": 0,
                "runs": 0,
                "successes": 0,
                "failures": 0,
                "items_processed": 0,
                "items_checked": 0,
                "items_qualified": 0,
                "items_directional": 0,
                "items_score_qualified": 0,
                "items_with_plan": 0,
                "rejection_reasons": {},
                "last_started_at": None,
                "last_finished_at": None,
                "last_success_at": None,
                "last_duration_seconds": None,
                "average_duration_seconds": None,
                "last_error": None,
            }
            for spec in ENGINE_SPECS
        }
        self._duration_totals = {name: 0.0 for name in ENGINE_NAMES}

    def start(self, name: str) -> float:
        state = self._state[name]
        state["active"] += 1
        state["runs"] += 1
        state["status"] = "running"
        state["last_started_at"] = time.time()
        return time.monotonic()

    def success(
        self, name: str, started: float, *, items: int = 0,
        qualified: int | None = None,
        checked: int | None = None,
        directional: int | None = None,
        score_qualified: int | None = None,
        with_plan: int | None = None,
    ) -> None:
        state = self._state[name]
        duration = max(0.0, time.monotonic() - started)
        state["active"] = max(0, state["active"] - 1)
        state["successes"] += 1
        processed = max(0, int(items))
        state["items_processed"] += processed
        if qualified is not None:
            checked_count = processed if checked is None else min(
                processed, max(0, int(checked))
            )
            state["items_checked"] += checked_count
            state["items_qualified"] += min(checked_count, max(0, int(qualified)))
        for field, value in (
            ("items_directional", directional),
            ("items_score_qualified", score_qualified),
            ("items_with_plan", with_plan),
        ):
            if value is not None:
                state[field] += min(processed, max(0, int(value)))
        state["last_finished_at"] = time.time()
        state["last_success_at"] = state["last_finished_at"]
        state["last_duration_seconds"] = round(duration, 3)
        self._duration_totals[name] += duration
        state["average_duration_seconds"] = round(
            self._duration_totals[name] / state["successes"], 3
        )
        state["last_error"] = None
        state["status"] = "running" if state["active"] else "healthy"

    def reject(self, name: str, reason: str, *, count: int = 1) -> None:
        """Accumulate non-vetoing diagnostic reasons for validator rejections."""
        if count <= 0:
            return
        reasons = self._state[name]["rejection_reasons"]
        reasons[reason] = reasons.get(reason, 0) + int(count)

    def failure(self, name: str, started: float, error: BaseException) -> None:
        state = self._state[name]
        duration = max(0.0, time.monotonic() - started)
        state["active"] = max(0, state["active"] - 1)
        state["failures"] += 1
        state["last_finished_at"] = time.time()
        state["last_duration_seconds"] = round(duration, 3)
        # Store only the exception type; exception text may contain secrets or URLs.
        state["last_error"] = type(error).__name__
        state["status"] = "degraded"

    def snapshot(self) -> list[dict[str, Any]]:
        return [dict(name=name, **state) for name, state in self._state.items()]

    def last_success_monotonic_age(self, name: str) -> float | None:
        stamp = self._state[name]["last_success_at"] or self._created_at
        return max(0.0, time.time() - float(stamp))


class SelfHealingEngine:
    """Bounded runtime recovery; it never edits source code or changes trading policy."""

    def __init__(
        self,
        registry: EngineRegistry,
        *,
        max_attempts: int = 3,
        cooldown_seconds: int = 60,
    ) -> None:
        self.registry = registry
        self.max_attempts = max(1, int(max_attempts))
        self.cooldown_seconds = max(1, int(cooldown_seconds))
        self._attempts = 0
        self._last_attempt = 0.0
        self._exhausted_logged = False

    async def recover_stale_scan(
        self,
        scan_lock: asyncio.Lock,
        scan_callback: Callable[[], Awaitable[None]],
        *,
        stale_after_seconds: int,
    ) -> str:
        """Retry a stale scheduled scan once at a time, with a strict retry budget."""
        age = self.registry.last_success_monotonic_age("coordinator")
        if age is None:
            # Give the first scheduled scan time to start before recovery is considered.
            age = 0.0
        if age < stale_after_seconds:
            self._attempts = 0
            self._exhausted_logged = False
            return "healthy"
        if scan_lock.locked():
            return "busy"
        now = time.monotonic()
        if now - self._last_attempt < self.cooldown_seconds:
            return "cooldown"
        if self._attempts >= self.max_attempts:
            if not self._exhausted_logged:
                log.error(
                    "Self-healing scan retry budget exhausted; manual inspection required"
                )
                self._exhausted_logged = True
            return "exhausted"

        started = self.registry.start("self_healing")
        self._attempts += 1
        self._last_attempt = now
        try:
            before = self.registry.last_success_monotonic_age("coordinator")
            await scan_callback()
            after = self.registry.last_success_monotonic_age("coordinator")
            recovered = after is not None and (before is None or after < before)
            if recovered:
                self.registry.success("self_healing", started, items=1)
                self._attempts = 0
                log.warning("Self-healing recovered a stale scheduled market scan")
                return "recovered"
            self.registry.failure("self_healing", started, RuntimeError("ScanNotRecovered"))
            return "failed"
        except Exception as exc:
            self.registry.failure("self_healing", started, exc)
            log.exception("Self-healing scan recovery attempt failed")
            return "failed"



def record_analysis_validators(registry: EngineRegistry, results: list[Any]) -> None:
    """Audit validator evidence and expose why frames do not qualify; never veto signals."""
    frames = [
        frame
        for result in results
        for frame in (getattr(result, "timeframe_analyses", {}) or {}).values()
    ]

    started = registry.start("trend_validator")
    directional = sum(
        getattr(frame, "direction", "NEUTRAL") in {"BUY", "SELL"}
        for frame in frames
    )
    score_qualified = sum(
        getattr(frame, "direction", "NEUTRAL") in {"BUY", "SELL"}
        and int(getattr(frame, "score", 0) or 0) >= 75
        for frame in frames
    )
    registry.success(
        "trend_validator", started, items=len(frames), qualified=directional,
        directional=directional, score_qualified=score_qualified,
    )

    started = registry.start("ict_validator")
    ict_valid = 0
    for frame in frames:
        plan = getattr(frame, "plan", None) or {}
        if not plan:
            reason = (
                getattr(frame, "direction_reason", None)
                if getattr(frame, "direction", "NEUTRAL") == "NEUTRAL"
                else None
            )
            reason = (
                reason
                or getattr(frame, "plan_rejection_reason", None)
                or "plan_reason_unavailable"
            )
            continue
        try:
            low, high = float(plan["fvg_low"]), float(plan["fvg_high"])
            entry_low = float(plan["entry_low"])
            entry_high = float(plan["entry_high"])
        except (KeyError, TypeError, ValueError, OverflowError):
            registry.reject("ict_validator", "missing_fvg_or_entry_fields")
            continue
        if not all(math.isfinite(value) for value in (low, high, entry_low, entry_high)):
            registry.reject("ict_validator", "non_finite_fvg_or_entry_values")
            continue
        if not (0 < low < high and 0 < entry_low < entry_high):
            registry.reject("ict_validator", "invalid_fvg_or_entry_geometry")
            continue
        # Entry zones are currently built directly from the selected FVG.
        # Keep a mismatch visible, but do not require exact float equality.
        if not (
            abs(low - entry_low) <= max(abs(low), 1.0) * 1e-9
            and abs(high - entry_high) <= max(abs(high), 1.0) * 1e-9
        ):
            registry.reject("ict_validator", "entry_zone_differs_from_fvg")
            continue
        ict_valid += 1
    registry.success(
        "ict_validator", started, items=len(frames),
        checked=sum(bool(getattr(frame, "plan", None)) for frame in frames),
        qualified=ict_valid,
        with_plan=sum(bool(getattr(frame, "plan", None)) for frame in frames),
    )

    started = registry.start("risk_validator")
    risk_valid = 0
    for frame in frames:
        plan = getattr(frame, "plan", None) or {}
        if not plan:
            direction_reason = (
                getattr(frame, "direction_reason", None)
                if getattr(frame, "direction", "NEUTRAL") == "NEUTRAL"
                else None
            )
            reason = (
                direction_reason
                or getattr(frame, "plan_rejection_reason", None)
                or "plan_reason_unavailable"
            )
            continue
        try:
            entry_low = float(plan["entry_low"])
            entry_high = float(plan["entry_high"])
            stop = float(plan["stop_loss"])
            target = float(plan["take_profit"])
            declared_rr = float(plan["risk_reward"])
        except (KeyError, TypeError, ValueError, OverflowError):
            registry.reject("risk_validator", "missing_risk_fields")
            continue
        if not all(
            math.isfinite(value)
            for value in (entry_low, entry_high, stop, target, declared_rr)
        ):
            registry.reject("risk_validator", "non_finite_risk_values")
            continue
        direction = getattr(frame, "direction", "")
        if direction == "BUY":
            geometry = 0 < stop < entry_low <= entry_high < target
            risk = entry_high - stop
            reward = target - entry_high
        elif direction == "SELL":
            geometry = 0 < target < entry_low <= entry_high < stop
            risk = stop - entry_low
            reward = entry_low - target
        else:
            geometry = False
            risk = reward = 0.0
        if not geometry:
            registry.reject("risk_validator", "invalid_stop_target_geometry")
            continue
        if risk <= 0 or reward <= 0:
            registry.reject("risk_validator", "non_positive_risk_or_reward")
            continue
        actual_rr = reward / risk
        if declared_rr < 1.5 or actual_rr < 1.5:
            registry.reject("risk_validator", "risk_reward_below_1_5")
            continue
        risk_valid += 1
    registry.success(
        "risk_validator", started, items=len(frames),
        checked=sum(bool(getattr(frame, "plan", None)) for frame in frames),
        qualified=risk_valid,
        with_plan=sum(bool(getattr(frame, "plan", None)) for frame in frames),
    )
