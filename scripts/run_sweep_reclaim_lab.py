from __future__ import annotations

import argparse
import asyncio
import csv
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from holm.market_data import BinancePublicClient
from holm.sweep_reclaim import metrics, replay_symbol
from scripts.run_historical_walk_forward import (
    DEFAULT_SYMBOLS,
    fetch_funding_rates,
    fetch_klines,
)


def aggregate(trades: list[dict[str, Any]], dimension: str) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        grouped.setdefault(str(trade.get(dimension, "UNKNOWN")), []).append(trade)
    return {
        key: metrics(sorted(items, key=lambda item: item["entry_time"]))
        for key, items in sorted(grouped.items())
    }


def write_csv(path: Path, trades: list[dict[str, Any]]) -> None:
    fields = [
        "symbol", "timeframe", "direction", "signal_time", "entry_time",
        "exit_time", "entry_price", "exit_price", "stop_loss", "take_profit",
        "score", "exit_reason", "bars_held", "gross_pnl", "fees",
        "funding_pnl", "net_pnl", "net_r", "same_candle_stop_target",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(trades)


async def run(args: argparse.Namespace) -> dict[str, Any]:
    client = BinancePublicClient(timeout=20.0)
    start_ms = int(datetime.fromisoformat(args.start).replace(tzinfo=UTC).timestamp() * 1000)
    end_dt = (
        datetime.now(UTC) if args.end == "now"
        else datetime.fromisoformat(args.end).replace(tzinfo=UTC)
    )
    end_ms = int(end_dt.timestamp() * 1000)
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    timeframes = [item.strip() for item in args.timeframes.split(",") if item.strip()]
    if not symbols or len(symbols) > 12 or len(set(symbols)) != len(symbols):
        raise SystemExit("Provide 1-12 unique USD-M symbols")
    if not timeframes or any(item not in {"1h", "4h"} for item in timeframes):
        raise SystemExit("Sweep-reclaim research is predeclared for 1h and 4h only")

    funding = {
        symbol: await fetch_funding_rates(client, symbol, start_ms, end_ms)
        for symbol in symbols
    }
    async def load(symbol: str, timeframe: str):
        candles = await fetch_klines(client, symbol, timeframe, start_ms, end_ms)
        return symbol, timeframe, candles

    loaded = await asyncio.gather(*(
        load(symbol, timeframe)
        for symbol in symbols
        for timeframe in timeframes
    ))
    scenarios = {
        "base_5bps_fee_2bps_slippage": (5.0, 2.0),
        "moderate_8bps_fee_4bps_slippage": (8.0, 4.0),
        "severe_10bps_fee_6bps_slippage": (10.0, 6.0),
    }
    scenario_reports: dict[str, Any] = {}
    base_results = []
    for scenario, (fee, slippage) in scenarios.items():
        results = []
        for symbol, timeframe, candles in loaded:
            if len(candles) < 120:
                results.append({
                    "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
                    "trades": [], "in_sample": metrics([]), "out_of_sample": metrics([]),
                    "data_status": "INSUFFICIENT_HISTORY",
                })
                continue
            item = replay_symbol(
                symbol, timeframe, candles, funding[symbol],
                fee_bps=fee, slippage_bps=slippage, max_hold_bars=args.max_hold_bars,
            )
            item["data_status"] = "OK"
            results.append(item)
        all_oos = [
            trade for item in results for trade in item["trades"]
            if item.get("split_timestamp") is not None
            and int(trade["signal_time"]) >= int(item["split_timestamp"])
        ]
        all_is = [
            trade for item in results for trade in item["trades"]
            if item.get("split_timestamp") is not None
            and int(trade["signal_time"]) < int(item["split_timestamp"])
            and int(trade["exit_time"]) < int(item["split_timestamp"])
        ]
        scenario_reports[scenario] = {
            "fee_bps_per_side": fee,
            "slippage_bps_per_side": slippage,
            "in_sample": metrics(sorted(all_is, key=lambda item: item["entry_time"])),
            "out_of_sample": metrics(sorted(all_oos, key=lambda item: item["entry_time"])),
            "by_symbol": aggregate(all_oos, "symbol"),
            "by_timeframe": aggregate(all_oos, "timeframe"),
            "by_direction": aggregate(all_oos, "direction"),
            "results": results,
        }
        if scenario == "base_5bps_fee_2bps_slippage":
            base_results = results

    base = scenario_reports["base_5bps_fee_2bps_slippage"]
    moderate = scenario_reports["moderate_8bps_fee_4bps_slippage"]["out_of_sample"]
    is_metrics = base["in_sample"]
    oos_metrics = base["out_of_sample"]
    robust = (
        oos_metrics["trades"] >= 100
        and is_metrics["expectancy_r"] is not None and is_metrics["expectancy_r"] > 0
        and is_metrics["profit_factor"] is not None and is_metrics["profit_factor"] > 1
        and oos_metrics["expectancy_r"] is not None and oos_metrics["expectancy_r"] > 0
        and oos_metrics["profit_factor"] is not None and oos_metrics["profit_factor"] > 1
        and moderate["expectancy_r"] is not None and moderate["expectancy_r"] > 0
        and moderate["profit_factor"] is not None and moderate["profit_factor"] > 1
    )
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "ISOLATED_RESEARCH_ONLY_NO_PRODUCTION_SIDE_EFFECTS",
        "strategy": (
            "Closed-candle liquidity sweep and reclaim; enter next candle open; "
            "stop beyond sweep extreme plus 0.15 ATR; fixed 2R target"
        ),
        "symbols": symbols,
        "timeframes": timeframes,
        "requested_start": args.start,
        "requested_end": args.end,
        "chronological_split": (
            "First 70% in-sample; final 30% out-of-sample per symbol/timeframe"
        ),
        "entry_policy": "immediate next-bar open; no post-alert retest and no chase filter",
        "selection_policy": (
            "No parameter optimization; fixed lookback 20; "
            "fixed 0.15 ATR stop buffer; fixed 2R target"
        ),
        "scenarios": scenario_reports,
        "validation": "REVIEW_REQUIRED_NO_AUTOMATIC_PASS" if robust else "NO_VALIDATED_EDGE",
        "win_probability_claim": None,
        "limitations": [
            "Historical OHLCV cannot reveal intrabar ordering; stop is "
            "prioritized when both barriers are hit in one candle.",
            "Market impact, liquidation, partial fills and latency are not modeled.",
            "The candidate is a research-only challenger and does not alter "
            "Holm production signals.",
            "A positive backtest is not proof of future profitability; "
            "independent shadow observation remains required.",
        ],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\\n", encoding="utf-8")
    base_oos = [
        trade for item in base_results for trade in item["trades"]
        if item.get("split_timestamp") is not None
        and int(trade["signal_time"]) >= int(item["split_timestamp"])
    ]
    write_csv(output.with_suffix(".csv"), sorted(base_oos, key=lambda item: item["entry_time"]))
    print(json.dumps({
        "validation": report["validation"],
        "base_in_sample": base["in_sample"],
        "base_out_of_sample": base["out_of_sample"],
        "moderate_cost_out_of_sample": moderate,
        "report_file": str(output),
        "csv_file": str(output.with_suffix(".csv")),
    }, indent=2, sort_keys=True))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Shadow-only immediate-entry liquidity sweep/reclaim research"
    )
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--timeframes", default="1h,4h")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="now")
    parser.add_argument("--output", default="holm-sweep-reclaim-report.json")
    parser.add_argument("--max-hold-bars", type=int, default=24)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
