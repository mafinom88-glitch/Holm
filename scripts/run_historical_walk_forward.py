from __future__ import annotations

import argparse
import asyncio
import csv
import json
import time
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any

from holm.analysis import analyze_candles
from holm.market_data import BinancePublicClient
from holm.plans import build_trade_plan
from holm.walk_forward import metrics, walk_forward_symbol

INTERVAL_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
DEFAULT_SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT",
    "XRPUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT",
)


def normalize_klines(raw_rows: list[list[Any]]) -> list[dict[str, Any]]:
    """Validate and deduplicate raw Binance USD-M klines by open timestamp."""
    by_timestamp: dict[int, dict[str, Any]] = {}
    for item in raw_rows:
        if not isinstance(item, (list, tuple)) or len(item) < 7:
            continue
        try:
            timestamp = int(item[0])
            open_price, high, low, close, volume = map(float, item[1:6])
            close_time = int(item[6])
            if (
                timestamp < 0 or close_time < timestamp
                or not all(isfinite(value) for value in (
                    open_price, high, low, close, volume
                ))
                or high < max(open_price, close)
                or low > min(open_price, close)
                or high < low or volume < 0
            ):
                continue
            by_timestamp[timestamp] = {
                "timestamp": timestamp, "open": open_price, "high": high,
                "low": low, "close": close, "volume": volume,
                "close_time": close_time,
            }
        except (TypeError, ValueError, OverflowError):
            continue
    return [by_timestamp[key] for key in sorted(by_timestamp)]


async def fetch_klines(
    client: BinancePublicClient, symbol: str, interval: str, start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    """Paginate public USD-M klines without gaps, duplicates, or moving cursors backwards."""
    cursor = start_ms
    rows: list[list[Any]] = []
    previous_open = -1
    while cursor <= end_ms:
        batch = await client._get(
            client._futures, "/fapi/v1/klines",
            {"symbol": symbol, "interval": interval, "startTime": cursor,
             "endTime": end_ms, "limit": 1500},
        )
        if not isinstance(batch, list) or not batch:
            break
        valid = [item for item in batch if isinstance(item, (list, tuple)) and len(item) > 6]
        if not valid:
            break
        valid.sort(key=lambda item: int(item[0]))
        fresh = [
            item for item in valid
            if cursor <= int(item[0]) <= end_ms and int(item[0]) > previous_open
        ]
        if not fresh:
            raise RuntimeError(
                f"Binance kline pagination made no progress for {symbol}:{interval}"
            )
        rows.extend(fresh)
        previous_open = int(fresh[-1][0])
        next_cursor = previous_open + INTERVAL_MS[interval]
        if next_cursor <= cursor:
            raise RuntimeError("Kline pagination cursor did not advance")
        cursor = next_cursor
        if len(batch) < 1500:
            break
    normalized = normalize_klines(rows)
    now_ms = int(time.time() * 1000)
    return [
        item for item in normalized
        if int(item.get("close_time", 0)) < now_ms
        and int(item["timestamp"]) + INTERVAL_MS[interval] <= end_ms + INTERVAL_MS[interval]
    ]


async def fetch_funding_rates(
    client: BinancePublicClient, symbol: str, start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    """Paginate historical USD-M funding settlements for realistic holding-cost accounting."""
    cursor = start_ms
    output: list[dict[str, Any]] = []
    previous_time = -1
    while cursor <= end_ms:
        batch = await client._get(
            client._futures, "/fapi/v1/fundingRate",
            {"symbol": symbol, "startTime": cursor, "endTime": end_ms, "limit": 1000},
        )
        if not isinstance(batch, list) or not batch:
            break
        fresh = sorted(
            (item for item in batch if int(item.get("fundingTime", -1)) >= cursor
             and int(item.get("fundingTime", -1)) > previous_time),
            key=lambda item: int(item["fundingTime"]),
        )
        if not fresh:
            raise RuntimeError(f"Funding pagination made no progress for {symbol}")
        output.extend(fresh)
        previous_time = int(fresh[-1]["fundingTime"])
        cursor = previous_time + 1
        if len(batch) < 1000:
            break
    return output


def write_csv(path: Path, results: list[dict[str, Any]]) -> None:
    fields = [
        "symbol", "timeframe", "direction", "signal_time", "entry_time", "exit_time",
        "entry_price", "exit_price", "stop_loss", "take_profit", "score",
        "exit_reason", "bars_held", "gross_pnl", "fees", "funding_pnl",
        "net_pnl", "net_r", "confirmation_bars_after_signal",
        "entry_bars_after_signal", "same_candle_stop_target",
        "score_breakdown", "evidence", "cautions",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for result in results:
            writer.writerows(result["trades"])



def build_specialist_attribution(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Measure shadow specialist agreement without changing trade eligibility."""
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for trade in trades:
        diagnostics = trade.get("specialist_diagnostics") or {}
        for specialist in diagnostics.get("specialists", []):
            name = str(specialist.get("name", "UNKNOWN"))
            status = str(specialist.get("status", "ABSTAIN"))
            vote = str(specialist.get("direction", "NEUTRAL"))
            primary = str(diagnostics.get("primary_direction", trade.get("direction", "NEUTRAL")))
            if status != "OBSERVED":
                relation = "ABSTAIN"
            elif vote not in {"BUY", "SELL"}:
                # Context specialists classify conditions but do not cast trade votes.
                relation = "CONTEXT_ONLY"
            else:
                relation = "AGREES" if vote == primary else "OPPOSES"
            grouped.setdefault(name, {}).setdefault(relation, []).append(trade)
    return {
        name: {
            relation: metrics(sorted(items, key=lambda item: (
                int(item.get("entry_time", 0)), int(item.get("exit_time", 0))
            )))
            for relation, items in sorted(relations.items())
        }
        for name, relations in sorted(grouped.items())
    }


def build_policy_screen(
    in_sample: list[dict[str, Any]], out_of_sample: list[dict[str, Any]],
) -> dict[str, Any]:
    """Screen fixed research filters on IS only; OOS is validation, never selection."""
    def specialist_vote(trade: dict[str, Any], name: str) -> bool:
        diagnostics = trade.get("specialist_diagnostics") or {}
        return any(
            item.get("name") == name
            and item.get("status") == "OBSERVED"
            and item.get("direction") == trade.get("direction")
            for item in diagnostics.get("specialists", [])
        )

    policies = {
        "baseline": lambda trade: True,
        "no_primary_conflict": lambda trade: not (
            (trade.get("specialist_diagnostics") or {}).get(
                "primary_direction_conflict", False
            )
        ),
        "market_structure_agrees": lambda trade: specialist_vote(
            trade, "market_structure"
        ),
        "ict_liquidity_agrees": lambda trade: specialist_vote(
            trade, "ict_liquidity"
        ),
        "auction_volume_agrees": lambda trade: specialist_vote(
            trade, "auction_volume"
        ),
        "market_structure_and_ict_agree": lambda trade: (
            specialist_vote(trade, "market_structure")
            and specialist_vote(trade, "ict_liquidity")
        ),
        "no_auction_volume_vote": lambda trade: not specialist_vote(
            trade, "auction_volume"
        ),
        "score_75_84": lambda trade: 75 <= int(trade.get("score", 0)) < 85,
        "score_below_85": lambda trade: int(trade.get("score", 0)) < 85,
        "exclude_score_90_plus": lambda trade: int(trade.get("score", 0)) < 90,
    }
    output = {}
    for name, predicate in policies.items():
        train = [trade for trade in in_sample if predicate(trade)]
        validation = [trade for trade in out_of_sample if predicate(trade)]
        train_metrics = metrics(train)
        eligible = (
            train_metrics["trades"] >= 50
            and train_metrics["expectancy_r"] is not None
            and train_metrics["expectancy_r"] > 0
            and train_metrics["profit_factor"] is not None
            and train_metrics["profit_factor"] > 1
        )
        output[name] = {
            "in_sample": train_metrics,
            "out_of_sample": metrics(validation),
            "status": "OOS_VALIDATION_REQUIRED" if eligible else "NOT_ELIGIBLE_IN_SAMPLE",
        }
    return {
        "selection_basis": "fixed_predeclared_filters; in-sample only",
        "minimum_in_sample_trades": 50,
        "policy_selected": None,
        "policies": output,
        "warning": (
            "No policy is selected automatically. OOS metrics are validation only; "
            "they must not be used to tune or choose filters."
        ),
    }


def build_execution_diagnostics(
    in_sample: list[dict[str, Any]], out_of_sample: list[dict[str, Any]],
) -> dict[str, Any]:
    """Expose retest delay and OHLCV barrier ambiguity without changing outcomes."""
    def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
        wait_buckets = {
            "1_bar": [], "2_to_4_bars": [], "5_to_8_bars": [],
            "9_to_16_bars": [], "unknown": [],
        }
        same_candle = {"both_barriers_hit": [], "not_both": []}
        for trade in trades:
            delay = trade.get("confirmation_bars_after_signal")
            if delay is None:
                wait_buckets["unknown"].append(trade)
            elif int(delay) == 1:
                wait_buckets["1_bar"].append(trade)
            elif int(delay) <= 4:
                wait_buckets["2_to_4_bars"].append(trade)
            elif int(delay) <= 8:
                wait_buckets["5_to_8_bars"].append(trade)
            else:
                wait_buckets["9_to_16_bars"].append(trade)
            key = (
                "both_barriers_hit"
                if trade.get("same_candle_stop_target") else "not_both"
            )
            same_candle[key].append(trade)
        return {
            "confirmation_delay": {
                key: metrics(items) for key, items in wait_buckets.items()
            },
            "same_candle_barrier_ambiguity": {
                key: metrics(items) for key, items in same_candle.items()
            },
        }

    return {
        "method": (
            "Descriptive only; no strategy selection. Delay counts candles from "
            "the signal candle to the closed retest-confirmation candle. Same-candle "
            "stop/target cases retain conservative stop-first accounting."
        ),
        "in_sample": summarize(in_sample),
        "out_of_sample": summarize(out_of_sample),
    }


def build_diagnostic_breakdowns(
    results: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Separate clean IS/OOS trades and summarize performance by key dimensions."""
    in_sample: list[dict[str, Any]] = []
    out_of_sample: list[dict[str, Any]] = []
    boundary_crossing = 0
    for result in results:
        split_time = result.get("split_timestamp")
        if split_time is None:
            continue
        split_time = int(split_time)
        for trade in result.get("trades", []):
            signal_time = int(trade.get("signal_time", 0))
            exit_time = int(trade.get("exit_time", 0))
            if signal_time >= split_time:
                out_of_sample.append(trade)
            elif exit_time < split_time:
                in_sample.append(trade)
            else:
                # An IS signal whose simulated position exits at/after the split
                # is excluded from clean IS metrics to prevent boundary leakage.
                boundary_crossing += 1

    def sort_key(item):
        return (
            int(item.get("entry_time", 0)), int(item.get("exit_time", 0)),
            str(item.get("symbol", "")), str(item.get("timeframe", "")),
        )
    in_sample.sort(key=sort_key)
    out_of_sample.sort(key=sort_key)

    def score_band(score: int) -> str:
        if score < 80:
            return "75-79"
        if score < 85:
            return "80-84"
        if score < 90:
            return "85-89"
        if score < 95:
            return "90-94"
        return "95+"

    dimensions = ("symbol", "timeframe", "direction", "score_band", "exit_reason")

    def summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for trade in trades:
            for dimension in dimensions:
                value = (
                    score_band(int(trade.get("score", 0)))
                    if dimension == "score_band"
                    else str(trade.get(dimension, "UNKNOWN"))
                )
                grouped.setdefault(dimension, {}).setdefault(value, []).append(trade)
        return {
            dimension: {
                value: metrics(sorted(items, key=sort_key))
                for value, items in sorted(groups.items())
            }
            for dimension, groups in sorted(grouped.items())
        }

    return {
        "in_sample": summarize(in_sample),
        "out_of_sample": summarize(out_of_sample),
        "clean_in_sample_trades": len(in_sample),
        "out_of_sample_trades": len(out_of_sample),
        "excluded_boundary_crossing_trades": boundary_crossing,
    }, out_of_sample


async def run(args: argparse.Namespace) -> dict[str, Any]:
    client = BinancePublicClient(timeout=20.0)
    start_dt = datetime.fromisoformat(args.start).replace(tzinfo=UTC)
    start_ms = int(start_dt.timestamp() * 1000)
    end_dt = (
        datetime.now(UTC) if args.end == "now"
        else datetime.fromisoformat(args.end).replace(tzinfo=UTC)
    )
    end_ms = int(end_dt.timestamp() * 1000)
    if start_ms >= end_ms:
        raise SystemExit("--start must be earlier than --end")
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    timeframes = [item.strip() for item in args.timeframes.split(",") if item.strip()]
    if not symbols or len(symbols) > 12 or len(set(symbols)) != len(symbols):
        raise SystemExit("Provide 1-12 unique USD-M symbols")
    if not timeframes or any(item not in INTERVAL_MS for item in timeframes):
        raise SystemExit("Timeframes must be selected from 15m,1h,4h,1d")

    funding = {
        symbol: await fetch_funding_rates(client, symbol, start_ms, end_ms)
        for symbol in symbols
    }
    async def load(symbol: str, timeframe: str) -> tuple[str, str, list[dict[str, Any]]]:
        candles = await fetch_klines(client, symbol, timeframe, start_ms, end_ms)
        if args.max_candles > 0:
            candles = candles[-args.max_candles:]
        return symbol, timeframe, candles

    loaded = await asyncio.gather(*(load(s, tf) for s in symbols for tf in timeframes))
    results = []
    for symbol, timeframe, candles in loaded:
        if len(candles) < 120:
            results.append({
                "symbol": symbol, "timeframe": timeframe, "candles": len(candles),
                "all_periods": metrics([]), "out_of_sample": metrics([]),
                "trades": [], "data_status": "INSUFFICIENT_HISTORY",
            })
            continue
        item = walk_forward_symbol(
            symbol, timeframe, candles, analyze_candles, build_trade_plan,
            funding[symbol], min_score=75, fee_bps=args.fee_bps,
            slippage_bps=args.slippage_bps, max_wait_bars=args.max_wait_bars,
            max_hold_bars=args.max_hold_bars,
        )
        item["data_status"] = "OK"
        results.append(item)

    diagnostic_breakdowns, all_oos = build_diagnostic_breakdowns(results)
    clean_in_sample = [
        trade
        for result in results
        for trade in result.get("trades", [])
        if result.get("split_timestamp") is not None
        and int(trade.get("signal_time", 0)) < int(result["split_timestamp"])
        and int(trade.get("exit_time", 0)) < int(result["split_timestamp"])
    ]
    in_sample_metrics = metrics(sorted(
        clean_in_sample,
        key=lambda item: (int(item.get("entry_time", 0)), int(item.get("exit_time", 0))),
    ))
    out_of_sample_metrics = metrics(all_oos)
    total_trades = len(all_oos)
    factor_names = sorted({
        name for trade in all_oos
        for name, points in (trade.get("score_breakdown") or {}).items()
        if int(points) > 0
    })
    factor_attribution = {}
    for factor in factor_names:
        present = [
            trade for trade in all_oos
            if int((trade.get("score_breakdown") or {}).get(factor, 0)) > 0
        ]
        absent = [
            trade for trade in all_oos
            if int((trade.get("score_breakdown") or {}).get(factor, 0)) <= 0
        ]
        factor_attribution[factor] = {
            "points": max(
                int((trade.get("score_breakdown") or {}).get(factor, 0))
                for trade in all_oos
            ),
            "present": metrics(present),
            "absent": metrics(absent),
        }
    report = {
        "schema_version": 3,
        "score_factor_attribution": factor_attribution,
        "specialist_attribution": build_specialist_attribution(all_oos),
        "in_sample_specialist_attribution": build_specialist_attribution(clean_in_sample),
        "policy_screen": build_policy_screen(clean_in_sample, all_oos),
        "in_sample_metrics": in_sample_metrics,
        "diagnostic_breakdowns": diagnostic_breakdowns,
        "execution_diagnostics": build_execution_diagnostics(clean_in_sample, all_oos),
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "SHADOW_ONLY_NO_PRODUCTION_SIDE_EFFECTS",
        "source": "Binance USD-M Futures public klines and historical fundingRate",
        "symbols": symbols, "timeframes": timeframes,
        "requested_start": args.start, "requested_end": args.end,
        "minimum_signal_score": 75,
        "chronological_split": "first 70% in-sample; final 30% out-of-sample",
        "execution_assumptions": {
            "entry": (
                "closed-candle retest confirmation: zone touched, close inside, "
                "directional candle; next-bar open fill only if still inside zone"
            ),
            "max_entry_wait_bars": args.max_wait_bars,
            "max_holding_bars": args.max_hold_bars,
            "fee_bps_per_side": args.fee_bps,
            "slippage_bps_per_side": args.slippage_bps,
            "funding": (
                "historical Binance USD-M funding settlements charged/credited " 
                "while position open"
            ),
            "same_candle_stop_and_target": "STOP_LOSS_FIRST",
            "overlapping_positions": "disabled per symbol/timeframe replay",
        },
        "out_of_sample": out_of_sample_metrics,
        "strategy_validation": (
            "INSUFFICIENT_OOS_SAMPLE" if total_trades < 100
            else "REJECTED_NEGATIVE_EXPECTANCY"
            if (
                in_sample_metrics["expectancy_r"] is None
                or out_of_sample_metrics["expectancy_r"] is None
                or in_sample_metrics["expectancy_r"] <= 0
                or out_of_sample_metrics["expectancy_r"] <= 0
                or in_sample_metrics["profit_factor"] is None
                or out_of_sample_metrics["profit_factor"] is None
                or in_sample_metrics["profit_factor"] <= 1
                or out_of_sample_metrics["profit_factor"] <= 1
            )
            else "REVIEW_REQUIRED_NO_AUTOMATIC_PASS"
        ),
        "win_probability_claim": None,
        "results": results,
        "limitations": [
            "OHLCV cannot reveal the true intrabar path; stop-first handling " 
            "is deliberately conservative.",
            "Fees and slippage are configurable assumptions, not account-specific realized costs.",
            "Historical funding is included; liquidation, market impact and " 
            "partial fills are not modeled.",
            "No automatic strategy PASS is issued; 100 OOS trades is only a " 
            "minimum review sample, not proof of edge.",
            "The analyzer and production score threshold are unchanged; this " 
            "harness is isolated shadow research only.",
        ],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\\n", encoding="utf-8")
    write_csv(output.with_suffix(".csv"), results)
    print(json.dumps({
        "strategy_validation": report["strategy_validation"],
        "out_of_sample": report["out_of_sample"],
        "result_file": str(output),
        "csv_file": str(output.with_suffix(".csv")),
    }, indent=2, sort_keys=True))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Shadow-only chronological Binance USD-M Futures walk-forward replay"
    )
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--timeframes", default="15m,1h,4h,1d")
    parser.add_argument("--start", default="2025-01-01")
    parser.add_argument("--end", default="now")
    parser.add_argument("--output", default="holm-walk-forward-report.json")
    parser.add_argument(
        "--max-candles", type=int, default=0,
        help="Optional latest-candle cap per symbol/timeframe",
    )
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--max-wait-bars", type=int, default=16)
    parser.add_argument("--max-hold-bars", type=int, default=96)
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
