from __future__ import annotations

import argparse
import asyncio
import json
import os
import resource
import time
from pathlib import Path

import holm.scanner as scanner
from holm.config import Settings
from holm.engine_runtime import DISCOVERY_ENGINE_NAMES, EngineRegistry, record_analysis_validators
from holm.market_data import BinancePublicClient
from holm.safety import safety_status
from holm.telegram_bot import (
    _confirmed_trade_levels,
    _entry_readiness,
    _entry_readiness_score,
    _near_ready_score,
)


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * percentile))))
    return round(ordered[index], 3)


def _runtime_limits() -> dict[str, object]:
    cpu_quota = _read_text("/sys/fs/cgroup/cpu.max")
    memory_limit = _read_text("/sys/fs/cgroup/memory.max")
    meminfo = _read_text("/proc/meminfo") or ""
    memory_total_kib = None
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            try:
                memory_total_kib = int(line.split()[1])
            except (IndexError, ValueError):
                pass
            break
    return {
        "host_visible_cpu_count": os.cpu_count(),
        "cgroup_cpu_max": cpu_quota,
        "cgroup_memory_max_bytes": memory_limit,
        "host_visible_memory_total_kib": memory_total_kib,
    }


def _signal_diagnostics(results: list, minimum_score: int) -> dict[str, dict[str, object]]:
    """Measure the existing Telegram eligibility gates without sending messages."""
    now_ms = int(time.time() * 1000)
    report: dict[str, dict[str, object]] = {}
    for timeframe in ("15m", "1h", "4h", "1d"):
        report[timeframe] = {
            "analyses": 0,
            "status_counts": {},
            "quality_counts": {},
            "alert_candidates": 0,
            "candidate_score_at_or_above_minimum": 0,
            "candidates_without_plan": 0,
            "readiness_histogram": {},
            "near_ready_score_histogram": {},
            "near_ready_90_or_95": 0,
            "readiness_incomplete": 0,
            "candidates_not_confirmed": 0,
            "confirmed_ready": 0,
            "candidate_details": [],
        }

    for result in results:
        frames = getattr(result, "timeframe_analyses", {}) or {}
        for timeframe, counts in report.items():
            frame = frames.get(timeframe)
            if frame is None:
                continue
            counts["analyses"] += 1
            status = str(getattr(frame, "status", "UNKNOWN"))
            quality = str(getattr(frame, "quality", "UNKNOWN"))
            status_counts = counts["status_counts"]
            quality_counts = counts["quality_counts"]
            status_counts[status] = status_counts.get(status, 0) + 1
            quality_counts[quality] = quality_counts.get(quality, 0) + 1
            if status != "ALERT_CANDIDATE":
                continue
            counts["alert_candidates"] += 1
            if not getattr(frame, "plan", None):
                counts["candidates_without_plan"] += 1
                continue
            if int(getattr(frame, "score", 0)) >= minimum_score:
                counts["candidate_score_at_or_above_minimum"] += 1
            else:
                continue
            try:
                readiness = _entry_readiness_score(frame, timeframe, now_ms)
                near_ready_score = _near_ready_score(frame, timeframe, now_ms)
            except Exception:
                readiness = -1
                near_ready_score = 0
            histogram = counts["readiness_histogram"]
            readiness_key = str(readiness)
            histogram[readiness_key] = histogram.get(readiness_key, 0) + 1
            near_histogram = counts["near_ready_score_histogram"]
            near_key = str(near_ready_score)
            near_histogram[near_key] = near_histogram.get(near_key, 0) + 1
            if near_ready_score in (90, 95):
                counts["near_ready_90_or_95"] += 1
            if readiness != 100:
                counts["readiness_incomplete"] += 1
            confirmed_levels = (
                _confirmed_trade_levels(frame, timeframe, now_ms)
                if readiness == 100 else None
            )
            gate_message = _entry_readiness(frame, timeframe, now_ms)
            counts["candidate_details"].append({
                "symbol": str(getattr(result, "symbol", "UNKNOWN")).split()[0],
                "direction": str(getattr(frame, "direction", "UNKNOWN")),
                "quality": quality,
                "analysis_score": int(getattr(frame, "score", 0)),
                "entry_readiness": readiness,
                "near_ready_score": near_ready_score,
                "confirmed_ready": confirmed_levels is not None,
                "blocking_reason": "READY" if confirmed_levels is not None else gate_message,
            })
            if confirmed_levels is None:
                counts["candidates_not_confirmed"] += 1
            else:
                counts["confirmed_ready"] += 1
    return report


async def _run(cycles: int, batch_size: int) -> dict[str, object]:
    if safety_status().get("mode") != "READ_ONLY":
        raise RuntimeError("Holm safety mode is not READ_ONLY")

    settings = Settings(
        _env_file=None,
        crypto_symbols_per_cycle=batch_size,
        scan_worker_count=15,
        analysis_timeout_seconds=12,
        min_signal_score=75,
    )
    client = BinancePublicClient(
        futures_base_url=settings.binance_futures_base_url,
        timeout=10.0,
    )
    registry = EngineRegistry()
    original_analyze = scanner.analyze_crypto
    active = 0
    peak_active = 0
    symbol_durations: list[float] = []
    cycle_reports: list[dict[str, object]] = []
    all_results = []
    cursor = 0

    async def measured_analyze(*args, **kwargs):
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        started = time.perf_counter()
        try:
            return await original_analyze(*args, **kwargs)
        finally:
            symbol_durations.append(time.perf_counter() - started)
            active -= 1

    scanner.analyze_crypto = measured_analyze
    wall_started = time.perf_counter()
    cpu_started = time.process_time()
    try:
        for cycle in range(1, cycles + 1):
            client.begin_scan_cycle(settings.order_flow_weight_budget)
            cycle_started = time.perf_counter()
            results, cursor, universe = await asyncio.wait_for(
                scanner.scan_market_universe_batch(
                    client,
                    settings,
                    cursor,
                    batch_size,
                    engine_registry=registry,
                ),
                timeout=600,
            )
            all_results.extend(results)
            record_analysis_validators(registry, results)
            cycle_reports.append({
                "cycle": cycle,
                "universe_size": len(universe),
                "requested_batch_size": batch_size,
                "completed_analyses": len(results),
                "failed_or_timed_out_analyses": max(
                    0, min(batch_size, len(universe)) - len(results)
                ),
                "elapsed_seconds": round(time.perf_counter() - cycle_started, 3),
                "symbols": [str(item.symbol).split()[0] for item in results],
            })
            if not universe:
                raise RuntimeError("Binance returned an empty eligible USD-M universe")
    finally:
        scanner.analyze_crypto = original_analyze

    wall_seconds = time.perf_counter() - wall_started
    cpu_seconds = time.process_time() - cpu_started
    peak_rss_kib = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    engine_rows = registry.snapshot()
    scanner_rows = [
        row for row in engine_rows
        if row["name"] in {
            "major_liquidity", "high_volatility", *DISCOVERY_ENGINE_NAMES,
        }
    ]
    exercised = [row["name"] for row in scanner_rows if row["items_processed"] > 0]
    not_exercised = [row["name"] for row in scanner_rows if row["items_processed"] == 0]
    return {
        "status": "completed",
        "safety": safety_status(),
        "market_data_scope": "Binance USD-M public endpoints only; no API keys",
        "settings": {
            "cycles": cycles,
            "batch_size": batch_size,
            "scan_worker_count": settings.scan_worker_count,
            "analysis_timeout_seconds": settings.analysis_timeout_seconds,
            "min_signal_score": settings.min_signal_score,
        },
        "runtime_environment": _runtime_limits(),
        "measurements": {
            "wall_seconds": round(wall_seconds, 3),
            "process_cpu_seconds": round(cpu_seconds, 3),
            "process_cpu_percent_of_one_core": (
                round(cpu_seconds / wall_seconds * 100, 2) if wall_seconds else None
            ),
            "peak_process_rss_kib": peak_rss_kib,
            "peak_concurrent_symbol_analyses": peak_active,
            "symbol_analysis_duration_seconds": {
                "count": len(symbol_durations),
                "p50": _percentile(symbol_durations, 0.50),
                "p95": _percentile(symbol_durations, 0.95),
                "max": round(max(symbol_durations), 3) if symbol_durations else None,
            },
        },
        "cycles": cycle_reports,
        "scanner_engine_coverage": {
            "exercised": exercised,
            "not_exercised_in_this_sample": not_exercised,
        },
        "signal_diagnostics_by_timeframe": _signal_diagnostics(
            all_results, settings.min_signal_score
        ),
        "engine_registry": engine_rows,
        "notes": [
            "This probe calls the real scanner batch and public market-data client.",
            (
                "No Telegram application, alert dispatch, private endpoint, order, "
                "or write operation is invoked."
            ),
            "This measures one-process async concurrency, not CPU-parallel worker processes.",
            "Signal diagnostics evaluate existing alert gates only; no Telegram message is sent.",
            (
                "Waiting rechecker, quality monitor and self-healing scheduler callbacks "
                "are not invoked by this isolated scan probe."
            ),
            (
                "Peak RSS is the probe process high-water mark; CPU percent is "
                "relative to one logical core."
            ),
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Holm VPS scanner runtime probe")
    parser.add_argument("--cycles", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=19)
    args = parser.parse_args()
    if not 1 <= args.cycles <= 5:
        parser.error("--cycles must be between 1 and 5")
    if not 1 <= args.batch_size <= 19:
        parser.error("--batch-size must be between 1 and 19")
    report = asyncio.run(_run(args.cycles, args.batch_size))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
