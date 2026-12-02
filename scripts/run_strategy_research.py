#!/usr/bin/env python3
"""Download public USD-M history and compare fixed rules on validation only."""
from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from math import isfinite
from pathlib import Path
from typing import Any

from holm.research_backtest import STRATEGIES, BacktestConfig, walk_forward_backtests
from holm.research_data import (
    INTERVAL_MS,
    download_funding_rates_archive,
    download_klines_archive,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--start-ms", type=int, required=True)
    parser.add_argument("--end-ms", type=int, required=True)
    parser.add_argument("--cache-dir", default=".research-cache")
    parser.add_argument("--output", default="reports/strategy-research.json")
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=3.0)
    parser.add_argument("--max-holding-bars", type=int, default=24)
    parser.add_argument("--minimum-trades", type=int, default=30)
    return parser


def _number(value: float | None) -> float | None:
    return value if value is not None and isfinite(value) else None


async def _research_symbol(
    symbol: str,
    args: argparse.Namespace,
    config: BacktestConfig,
) -> dict[str, Any]:
    candles, manifest = await download_klines_archive(
        symbol, args.interval, args.start_ms, args.end_ms,
        cache_dir=args.cache_dir,
    )
    base: dict[str, Any] = {
        "symbol": symbol,
        "interval": args.interval,
        "data_manifest": asdict(manifest),
        "validation": {},
        "final_holdout": "reserved_not_evaluated",
    }
    if len(candles) < 400:
        base["status"] = "INSUFFICIENT_CANDLE_HISTORY"
        return base
    if manifest.gaps:
        base["status"] = "DATA_GAPS_REQUIRE_REVIEW"
        return base
    validation_start = int(len(candles) * 0.70)
    validation_end = int(len(candles) * 0.85)
    if validation_start < 50 or validation_end - validation_start < 30:
        base["status"] = "INSUFFICIENT_VALIDATION_WINDOW"
        return base

    funding_end_ms = (
        int(candles[validation_end - 1]["timestamp"]) + INTERVAL_MS[args.interval]
    )
    funding = await download_funding_rates_archive(
        symbol, args.start_ms, funding_end_ms
    )
    base["funding_records"] = len(funding)
    base["funding_archive_sha256"] = sorted({
        str(item["source_sha256"]) for item in funding if "source_sha256" in item
    })
    if not funding:
        base["status"] = "FUNDING_HISTORY_MISSING_NOT_ZERO"
        return base

    # The final 15% is not passed to any strategy evaluation in this run.
    validation_candles = candles[:validation_end]
    results = {}
    for strategy in sorted(STRATEGIES):
        report = walk_forward_backtests(
            validation_candles,
            strategy,
            [(validation_start, validation_end)],
            config=config,
            funding_rates=funding,
        )[0]
        results[strategy] = {
            "status": (
                "INCONCLUSIVE_LOW_SAMPLE"
                if report.filled < args.minimum_trades
                else "MEASURED_NOT_PROMOTED"
            ),
            "signals": report.signals,
            "filled": report.filled,
            "wins": report.wins,
            "losses": report.losses,
            "ambiguous": report.ambiguous,
            "unresolved": report.unresolved,
            "win_rate": _number(report.win_rate),
            "net_expectancy_r": _number(report.expectancy_r),
            "profit_factor": _number(report.profit_factor),
            "max_drawdown_r": report.max_drawdown_r,
            "trades": [asdict(trade) for trade in report.trades],
        }
    base["status"] = "VALIDATION_COMPLETE_HOLDOUT_RESERVED"
    base["validation_window"] = {
        "start_index": validation_start,
        "end_index_exclusive": validation_end,
        "start_timestamp_ms": int(validation_candles[validation_start]["timestamp"]),
        "end_timestamp_ms": int(validation_candles[-1]["timestamp"]),
    }
    base["validation"] = results
    return base


async def _main(args: argparse.Namespace) -> int:
    symbols = sorted({item.strip().upper() for item in args.symbols.split(",") if item.strip()})
    if not symbols:
        raise ValueError("at least one symbol is required")
    config = BacktestConfig(
        fee_bps_per_side=args.fee_bps,
        slippage_bps_per_side=args.slippage_bps,
        max_holding_bars=args.max_holding_bars,
    )
    results = []
    for symbol in symbols:
        try:
            results.append(await _research_symbol(symbol, args, config))
        except Exception as exc:  # Report a failed symbol without hiding other symbols.
            results.append({"symbol": symbol, "status": "RESEARCH_ERROR",
                            "error": f"{type(exc).__name__}: {exc}"})
    output = {
        "scope": "public_binance_usdm_futures_only",
        "read_only": True,
        "strategy_count": len(STRATEGIES),
        "cost_model": {
            "fee_bps_per_side": args.fee_bps,
            "slippage_bps_per_side": args.slippage_bps,
            "funding": "timestamp_joined_actual_history",
        },
        "minimum_trades_for_measurement": args.minimum_trades,
        "holdout_policy": "final_15_percent_not_evaluated",
        "results": results,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, allow_nan=False), encoding="utf-8")
    print(f"Research report written to {path}")
    return 0 if any(item.get("status") == "VALIDATION_COMPLETE_HOLDOUT_RESERVED"
                     for item in results) else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(_parser().parse_args())))
