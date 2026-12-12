# isort: skip_file
from __future__ import annotations

import argparse
import json
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from holm.hybrid import evaluate_hybrid


TIMEFRAMES = ("15m", "1h", "4h", "1d")


def _make_snapshot(seed: int) -> dict[str, list[dict[str, Any]]]:
    frames = {}
    for frame_index, timeframe in enumerate(TIMEFRAMES):
        candles = []
        interval_scale = frame_index + 1
        base = 100.0 + seed * 0.07
        for index in range(250):
            wave = math.sin((index + seed) / (5.0 + frame_index)) * (
                0.8 + frame_index * 0.2
            )
            trend = index * (0.008 + frame_index * 0.003)
            close = base + trend + wave
            open_price = close - math.cos((index + seed) / 4.0) * 0.15
            spread = 0.25 + abs(math.sin(index / 9.0)) * 0.3
            candles.append({
                "timestamp": index * interval_scale,
                "open": open_price,
                "high": max(open_price, close) + spread,
                "low": min(open_price, close) - spread,
                "close": close,
                "volume": 1000.0 + (index % 17) * 20.0,
            })
        frames[timeframe] = candles
    return frames


def _evaluate_task(task: tuple[int, dict[str, list[dict[str, Any]]]]) -> float:
    seed, frames = task
    role = ("major_liquidity", "high_volatility", "discovery")[seed % 3]
    started = time.perf_counter()
    evaluate_hybrid(frames, scanner_role=role, quote_volume_usdt=75_000_000)
    return (time.perf_counter() - started) * 1000


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(percentile * len(ordered)) - 1)
    return round(ordered[index], 3)


def _resource_snapshot() -> dict[str, float | int | None]:
    try:
        import resource

        parent = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        return {
            "parent_max_rss_kb": int(parent.ru_maxrss),
            "children_max_rss_kb": int(children.ru_maxrss),
            "children_cpu_seconds": round(children.ru_utime + children.ru_stime, 3),
        }
    except (ImportError, OSError, ValueError):
        return {
            "parent_max_rss_kb": None,
            "children_max_rss_kb": None,
            "children_cpu_seconds": None,
        }


def run_benchmark(symbols: int = 120) -> dict[str, Any]:
    cpu_count = os.cpu_count() or 1
    worker_counts = sorted({
        1, min(2, cpu_count), min(4, cpu_count),
        min(6, cpu_count), min(8, cpu_count),
    })
    tasks = [(index, _make_snapshot(index)) for index in range(symbols)]
    results = []
    for workers in worker_counts:
        before_cpu = time.process_time()
        before_wall = time.perf_counter()
        before_resources = _resource_snapshot()
        with ProcessPoolExecutor(max_workers=workers) as executor:
            latencies = list(executor.map(_evaluate_task, tasks, chunksize=1))
        wall_seconds = time.perf_counter() - before_wall
        parent_cpu = time.process_time() - before_cpu
        resources = _resource_snapshot()
        child_cpu_before = before_resources["children_cpu_seconds"] or 0.0
        child_cpu_after = resources["children_cpu_seconds"] or 0.0
        results.append({
            "workers": workers,
            "symbols": symbols,
            "wall_seconds": round(wall_seconds, 3),
            "parent_cpu_seconds": round(parent_cpu, 3),
            "throughput_symbols_per_second": (
                round(symbols / wall_seconds, 3) if wall_seconds else None
            ),
            "latency_ms": {
                "p50": _percentile(latencies, 0.50),
                "p95": _percentile(latencies, 0.95),
                "p99": _percentile(latencies, 0.99),
                "max": round(max(latencies), 3) if latencies else None,
            },
            "children_cpu_seconds_delta": round(
                max(0.0, child_cpu_after - child_cpu_before), 3
            ),
        })
    return {
        "benchmark": (
            "pure hybrid evaluation; synthetic closed-candle snapshots; no network I/O"
        ),
        "host_cpu_count": cpu_count,
        "host_ram_bytes": (
            int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
            if hasattr(os, "sysconf") else None
        ),
        "parallelism_note": (
            "This measures ProcessPoolExecutor CPU scaling on the current runner only; "
            "it is not a VPS measurement and does not change "
            "Holm's production executor."
        ),
        "peak_resources_across_benchmark": _resource_snapshot(),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark bounded hybrid-analysis process pools"
    )
    parser.add_argument("--symbols", type=int, default=120)
    parser.add_argument(
        "--output", type=Path, default=Path("hybrid-worker-benchmark.json")
    )
    args = parser.parse_args()
    report = run_benchmark(max(1, args.symbols))
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
