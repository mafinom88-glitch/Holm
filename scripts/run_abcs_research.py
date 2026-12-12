from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import math
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

from holm.engine_runtime import discovery_engine_assignments
from holm.hybrid import _strategy_evidence
from holm.research import (
    SimulatedTrade,
    build_abcs_signals,
    compare_variants,
    simulate_trade_path,
    summarize_trades,
)
from holm.scanner import MAJOR_CRYPTO_PRIORITY

TIMEFRAMES = ("15m", "1h", "4h", "1d")
TIMEFRAME_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}


def _load_klines(path: Path) -> list[dict[str, Any]]:
    """Load Binance klines with or without a CSV header.

    Binance Vision archives are positional CSVs; the collector adds a header,
    but accepting the canonical positional layout as a fallback prevents a
    header spelling/BOM difference from aborting the entire historical replay.
    """
    rows: list[dict[str, Any]] = []
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        first = next(reader, None)
        if first is None:
            return rows

        normalized = [name.strip().lower() for name in first]
        header_aliases = {
            "open_time": ("open_time", "open time", "timestamp", "open_time_ms"),
            "close_time": ("close_time", "close time", "close_time_ms"),
            "open": ("open",),
            "high": ("high",),
            "low": ("low",),
            "close": ("close",),
            "volume": ("volume",),
            "quote_volume": ("quote_volume", "quote volume"),
        }
        positions: dict[str, int] = {}
        for field, aliases in header_aliases.items():
            match = next(
                (normalized.index(alias) for alias in aliases if alias in normalized),
                None,
            )
            if match is not None:
                positions[field] = match

        required_header_fields = (
            "open_time", "close_time", "open", "high", "low", "close", "volume"
        )
        has_header = all(field in positions for field in required_header_fields)
        if not has_header:
            # Binance's documented kline CSV column order.
            positions = {
                "open_time": 0, "open": 1, "high": 2, "low": 3,
                "close": 4, "volume": 5, "close_time": 6, "quote_volume": 7,
            }
            data_rows = [first]
        else:
            data_rows = []

        def append_row(item: list[str]) -> None:
            required = ("open_time", "close_time", "open", "high", "low", "close", "volume")
            if any(field not in positions or positions[field] >= len(item) for field in required):
                return
            try:
                row = {
                    "timestamp": int(item[positions["open_time"]]),
                    "close_time": int(item[positions["close_time"]]),
                    "open": float(item[positions["open"]]),
                    "high": float(item[positions["high"]]),
                    "low": float(item[positions["low"]]),
                    "close": float(item[positions["close"]]),
                    "volume": float(item[positions["volume"]]),
                    "quote_volume": (
                        float(item[positions["quote_volume"]])
                        if positions.get("quote_volume", len(item)) < len(item) else 0.0
                    ),
                }
            except (TypeError, ValueError, OverflowError):
                return
            if (
                row["timestamp"] >= 0 and row["close_time"] >= row["timestamp"]
                and row["low"] > 0 and row["high"] >= max(row["open"], row["close"])
                and row["low"] <= min(row["open"], row["close"])
                and row["volume"] >= 0
            ):
                rows.append(row)

        for item in data_rows:
            append_row(item)
        for item in reader:
            append_row(item)

    rows.sort(key=lambda item: item["timestamp"])
    deduped = {row["timestamp"]: row for row in rows}
    return [deduped[key] for key in sorted(deduped)]


def _load_trade_flow(path: Path) -> dict[int, dict[str, float | int | bool]]:
    result = {}
    if not path.exists():
        return result
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                timestamp = int(row["bar_open_ms"])
                values = {
                    "delta": float(row["delta"]),
                    "total_volume": float(row["total_volume"]),
                    "vwap": float(row["vwap"]),
                    "poc": float(row["poc"]),
                    "trade_count": int(row["trade_count"]),
                    "complete": row["complete"].strip().lower() == "true",
                }
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if (
                values["complete"] and values["total_volume"] > 0
                and all(math.isfinite(float(values[key])) for key in ("delta", "vwap", "poc"))
            ):
                result[timestamp] = values
    return result


def _scanner_assignments(
    candles_by_symbol: dict[str, dict[str, list[dict[str, Any]]]],
) -> dict[int, set[str]]:
    major = set(MAJOR_CRYPTO_PRIORITY[:4])
    candidates: dict[int, list[tuple[str, float]]] = defaultdict(list)
    for symbol, frames in candles_by_symbol.items():
        candles = frames.get("15m", [])
        for index in range(95, len(candles)):
            window = candles[index - 95:index + 1]
            close = float(candles[index]["close"])
            if close <= 0:
                continue
            high = max(float(item["high"]) for item in window)
            low = min(float(item["low"]) for item in window)
            range_pct = (high - low) / close * 100
            candidates[int(candles[index]["close_time"])].append((symbol, range_pct))
    result: dict[int, set[str]] = {}
    for timestamp, values in candidates.items():
        non_major = [(symbol, value) for symbol, value in values if symbol not in major]
        non_major.sort(key=lambda item: item[1], reverse=True)
        count = min(2, len(non_major))
        result[timestamp] = {symbol for symbol, _ in non_major[:count]}
    return result


def _scanner_for(
    symbol: str,
    timestamp: int,
    high_vol: dict[int, set[str]],
    discovery_assignments: dict[str, str],
) -> str:
    if symbol in set(MAJOR_CRYPTO_PRIORITY[:4]):
        return "major_liquidity"
    if symbol in high_vol.get(timestamp, set()):
        return "high_volatility"
    return discovery_assignments.get(symbol, "discovery_01")


def _replay_variant_signals(signals: dict[str, Any]) -> dict[str, Any]:
    """Add D as a fixed-weight B clone; D has its own replay cooldown."""
    output = dict(signals)
    if "B" in signals:
        output["D"] = signals["B"]
    return output


def _replay_variant_allowed(variant: str, signal: Any) -> bool:
    """D is a training-derived hypothesis that abstains in high-volatility regimes."""
    return not (variant == "D" and signal.regime == "high_volatility")


def _plan_fingerprint(signal) -> tuple[Any, ...] | None:
    if not signal.plan:
        return None
    return (
        signal.direction,
        round(float(signal.plan["entry_low"]), 8),
        round(float(signal.plan["entry_high"]), 8),
        round(float(signal.plan["stop_loss"]), 8),
        round(float(signal.plan["take_profit"]), 8),
    )


def _next_bar_open(candles: list[dict[str, Any]], index: int) -> float:
    """Return the first price observable after the closed signal candle."""
    if index < 0 or index + 1 >= len(candles):
        raise IndexError("A following candle is required for historical live price")
    return float(candles[index + 1]["open"])


def _dataset_symbols(dataset_dir: Path) -> list[str]:
    """Return kline symbols only; aggregated-trade sidecars are not markets."""
    suffix = "_15m.csv.gz"
    return sorted(
        path.name.removesuffix(suffix)
        for path in dataset_dir.glob(f"*{suffix}")
        if not path.name.endswith("_aggTrades_15m.csv.gz")
    )


def _coverage(
    candles_by_symbol: dict[str, dict[str, list[dict[str, Any]]]],
    missing_archives: list[str],
    flows_by_symbol: dict[str, dict[int, dict[str, float | int | bool]]] | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {"missing_archives": missing_archives, "symbols": {}}
    for symbol, frames in candles_by_symbol.items():
        report["symbols"][symbol] = {}
        for timeframe in TIMEFRAMES:
            rows = frames.get(timeframe, [])
            interval = TIMEFRAME_MS[timeframe]
            gaps = sum(
                max(0, (rows[index]["timestamp"] - rows[index - 1]["timestamp"]) // interval - 1)
                for index in range(1, len(rows))
            )
            report["symbols"][symbol][timeframe] = {
                "candles": len(rows),
                "first_close_ms": rows[0]["close_time"] if rows else None,
                "last_close_ms": rows[-1]["close_time"] if rows else None,
                "missing_intervals": gaps,
            }
    order_flow_report: dict[str, Any] = {}
    for symbol, rows in (flows_by_symbol or {}).items():
        ordered = sorted(rows)
        kline_rows = candles_by_symbol.get(symbol, {}).get("15m", [])
        expected = 0
        if kline_rows:
            first_open = int(kline_rows[0]["timestamp"])
            last_open = int(kline_rows[-1]["timestamp"])
            expected = max(0, (last_open - first_open) // TIMEFRAME_MS["15m"] + 1)
        observed = len(ordered)
        gaps = sum(
            max(0, (ordered[index] - ordered[index - 1]) // TIMEFRAME_MS["15m"] - 1)
            for index in range(1, len(ordered))
        )
        order_flow_report[symbol] = {
            # aggTrades only emits intervals containing at least one trade.
            # An absent interval is therefore not evidence of a missing archive
            # or data loss; it may simply have had no trades.
            "trade_active_15m_bars": observed,
            "kline_15m_intervals_in_span": expected,
            "intervals_without_recorded_trades": max(0, expected - observed),
            "gaps_between_trade_active_bars": gaps,
            "trade_activity_pct_of_kline_span": (
                round(observed / expected * 100, 2) if expected else None
            ),
            "total_aggregate_trades": sum(
                int(value.get("trade_count", 0)) for value in rows.values()
            ),
            "first_trade_active_bar_open_ms": ordered[0] if ordered else None,
            "last_trade_active_bar_open_ms": ordered[-1] if ordered else None,
            "interpretation": (
                "Trade activity density only; not data completeness. "
                "No-trade intervals are not classified as data gaps."
            ),
        }
    report["order_flow"] = order_flow_report
    return report


def _group_metrics(
    trades: list[SimulatedTrade], key: str, risk_per_trade_pct: float
) -> dict[str, Any]:
    values = sorted({getattr(trade, key) for trade in trades})
    return {
        str(value): compare_variants(
            [trade for trade in trades if getattr(trade, key) == value],
            risk_per_trade_pct=risk_per_trade_pct,
        )
        for value in values
    }


def _chronological_boundaries(
    candles_by_symbol: dict[str, dict[str, list[dict[str, Any]]]],
) -> tuple[int | None, int | None, int | None, int | None]:
    """Return fixed 60/20/20 calendar boundaries from the dataset time span."""
    timestamps = [
        int(row["timestamp"])
        for frames in candles_by_symbol.values()
        for rows in frames.values()
        for row in rows
    ]
    if not timestamps:
        return None, None, None, None
    start_ms, end_ms = min(timestamps), max(timestamps)
    span_ms = end_ms - start_ms
    return (
        start_ms,
        start_ms + int(span_ms * 0.6),
        start_ms + int(span_ms * 0.8),
        end_ms,
    )


def _chronological_trade_splits(
    trades: list[SimulatedTrade],
    train_end_ms: int | None,
    validation_end_ms: int | None,
) -> dict[str, list[SimulatedTrade]]:
    """Apply identical calendar cutoffs to every strategy/variant stream."""
    if train_end_ms is None or validation_end_ms is None:
        return {"train": [], "validation": [], "out_of_sample": []}
    return {
        "train": [
            trade for trade in trades
            if trade.signal_timestamp_ms <= train_end_ms
        ],
        "validation": [
            trade for trade in trades
            if train_end_ms < trade.signal_timestamp_ms <= validation_end_ms
        ],
        "out_of_sample": [
            trade for trade in trades
            if trade.signal_timestamp_ms > validation_end_ms
        ],
    }





def _chronological_segment_diagnostics(
    trades: list[SimulatedTrade],
    train_end_ms: int | None,
    validation_end_ms: int | None,
    risk_per_trade_pct: float,
) -> dict[str, Any]:
    """Break every time split down by market dimensions to locate unstable regimes."""
    split_rows = _chronological_trade_splits(
        trades, train_end_ms, validation_end_ms
    )
    dimensions = ("timeframe", "regime", "scanner", "symbol")
    report: dict[str, Any] = {}
    for split_name, rows in split_rows.items():
        split_report: dict[str, Any] = {
            "overall": compare_variants(
                rows, risk_per_trade_pct=risk_per_trade_pct
            )
        }
        for dimension in dimensions:
            values = sorted({
                str(getattr(trade, dimension))
                for trade in rows
            })
            split_report[dimension] = {
                value: compare_variants(
                    [
                        trade for trade in rows
                        if str(getattr(trade, dimension)) == value
                    ],
                    risk_per_trade_pct=risk_per_trade_pct,
                )
                for value in values
            }
        report[split_name] = split_report
    return {
        "method": (
            "Same fixed chronological 60/20/20 cutoffs as the primary report; "
            "dimensions are descriptive diagnostics and are not optimized filters."
        ),
        "splits": report,
    }


def _quality_threshold_sensitivity(
    trades: list[SimulatedTrade],
    train_end_ms: int | None,
    validation_end_ms: int | None,
    risk_per_trade_pct: float,
    thresholds: tuple[int, ...] = (75, 80, 85, 90),
) -> dict[str, Any]:
    """Compare stricter score cutoffs without changing production readiness gates."""
    split_rows = _chronological_trade_splits(
        trades, train_end_ms, validation_end_ms
    )
    report: dict[str, Any] = {}
    for split_name, rows in split_rows.items():
        report[split_name] = {}
        for threshold in thresholds:
            selected = [
                trade for trade in rows
                if trade.quality_score is not None
                and trade.quality_score >= threshold
            ]
            report[split_name][str(threshold)] = compare_variants(
                selected, risk_per_trade_pct=risk_per_trade_pct
            )
    return {
        "thresholds": list(thresholds),
        "field": "quality_score",
        "interpretation": (
            "A score is a signal-strength ranking, not a win probability. "
            "This is a sensitivity analysis of already generated READY trades; "
            "it does not alter production thresholds or establish a calibrated edge."
        ),
        "splits": report,
    }


def _ablation_report(
    trades: list[SimulatedTrade],
    risk_per_trade_pct: float,
    *,
    train_end_ms: int | None,
    validation_end_ms: int | None,
) -> dict[str, Any]:
    """Summarize isolated streams using the exact A/B/C calendar split boundaries."""
    grouped: dict[str, list[SimulatedTrade]] = defaultdict(list)
    for trade in trades:
        grouped[trade.variant].append(trade)
    result: dict[str, Any] = {}
    for label, rows in sorted(grouped.items()):
        decisive = [trade for trade in rows if trade.net_r is not None]
        values = [float(trade.net_r) for trade in decisive]
        count = len(values)
        average = sum(values) / count if count else None
        if count > 1 and average is not None:
            variance = sum((value - average) ** 2 for value in values) / (count - 1)
            margin = 1.96 * (variance ** 0.5) / (count ** 0.5)
            ci = [round(average - margin, 5), round(average + margin, 5)]
        else:
            ci = None
        split_rows = _chronological_trade_splits(
            rows, train_end_ms, validation_end_ms
        )
        result[label] = {
            "all": summarize_trades(rows, risk_per_trade_pct=risk_per_trade_pct),
            "train": summarize_trades(
                split_rows["train"], risk_per_trade_pct=risk_per_trade_pct
            ),
            "validation": summarize_trades(
                split_rows["validation"], risk_per_trade_pct=risk_per_trade_pct
            ),
            "out_of_sample": summarize_trades(
                split_rows["out_of_sample"], risk_per_trade_pct=risk_per_trade_pct
            ),
            "decisive_net_r_sample_size": count,
            "mean_net_r_approx_95pct_ci": ci,
            "confidence_note": (
                "Normal-approximation interval; descriptive only, not a claim of "
                "statistical significance. Small samples are inconclusive."
            ),
        }
    return {
        "status": "executed",
        "method": (
            "Independent C/adaptive signal stream per isolated family, isolated "
            "strategy, and two-family combination; shared precomputed evidence "
            "from the exact same closed-candle snapshot; separate trade cooldowns. "
            "Train/validation/OOS use the same calendar boundaries as A/B/C."
        ),
        "train_end_timestamp_ms": train_end_ms,
        "validation_end_timestamp_ms": validation_end_ms,
        "variants": result,
    }


def run_replay(
    dataset_dir: Path,
    *,
    min_quality_score: int = 75,
    fee_bps_per_side: float = 5.0,
    slippage_bps_per_side: float = 3.0,
    risk_per_trade_pct: float = 1.0,
    max_bars: int = 500,
) -> dict[str, Any]:
    symbols = _dataset_symbols(dataset_dir)
    if not symbols:
        raise ValueError("No 15m kline datasets found")
    candles_by_symbol: dict[str, dict[str, list[dict[str, Any]]]] = {}
    flows_by_symbol: dict[str, dict[int, dict[str, float | int | bool]]] = {}
    for symbol in symbols:
        candles_by_symbol[symbol] = {}
        for timeframe in TIMEFRAMES:
            path = dataset_dir / f"{symbol}_{timeframe}.csv.gz"
            if path.exists():
                candles_by_symbol[symbol][timeframe] = _load_klines(path)
        flows_by_symbol[symbol] = _load_trade_flow(
            dataset_dir / f"{symbol}_aggTrades_15m.csv.gz"
        )

    high_vol_roles = _scanner_assignments(candles_by_symbol)
    discovery_assignments = discovery_engine_assignments([
        symbol for symbol in candles_by_symbol
        if symbol not in set(MAJOR_CRYPTO_PRIORITY[:4])
    ])
    trades: list[SimulatedTrade] = []
    cost_scenarios = {
        "low_cost": (fee_bps_per_side * 0.5, slippage_bps_per_side * 0.5),
        "base": (fee_bps_per_side, slippage_bps_per_side),
        "stress": (fee_bps_per_side * 1.5, slippage_bps_per_side * 2.0),
    }
    trades_by_cost = {name: [] for name in cost_scenarios}
    variants = ("A", "B", "C", "D")
    near_ready_counts = {variant: 0 for variant in variants}
    near_ready_conversions = {variant: 0 for variant in variants}
    near_ready_expired = {variant: 0 for variant in variants}
    signal_counts = {variant: 0 for variant in variants}
    ablation_trades: list[SimulatedTrade] = []

    for symbol, frames in candles_by_symbol.items():
        flow_by_bar = flows_by_symbol[symbol]
        close_times = {
            timeframe: [int(row["close_time"]) for row in rows]
            for timeframe, rows in frames.items()
        }
        for timeframe in TIMEFRAMES:
            candles = frames.get(timeframe, [])
            if len(candles) < 82:
                continue
            next_allowed = {variant: 0 for variant in variants}
            pending_near = {variant: None for variant in variants}
            ablation_next_allowed: dict[str, int] = {}
            for index in range(80, len(candles) - 1):
                current = candles[index]
                signal_close = int(current["close_time"])
                context: dict[str, list[dict[str, Any]]] = {}
                for context_tf, context_rows in frames.items():
                    end_index = bisect.bisect_right(
                        close_times[context_tf], signal_close
                    )
                    history = context_rows[max(0, end_index - 250):end_index]
                    if len(history) >= 30:
                        context[context_tf] = history
                if len(context.get(timeframe, [])) < 40:
                    continue

                flow = {}
                fifteen = frames.get("15m", [])
                if fifteen:
                    pos = bisect.bisect_right(
                        close_times["15m"], signal_close
                    )
                    if pos:
                        latest_15m = fifteen[pos - 1]
                        summary = flow_by_bar.get(int(latest_15m["timestamp"]))
                        if summary:
                            flow["15m"] = summary

                recent_15m = context.get("15m", [])[-96:]
                quote_volume = (
                    sum(float(row.get("quote_volume", 0.0)) for row in recent_15m)
                    if recent_15m else None
                )
                scanner = _scanner_for(
                    symbol, signal_close, high_vol_roles, discovery_assignments
                )
                scanner_role = (
                    "major_liquidity" if scanner == "major_liquidity"
                    else "high_volatility" if scanner == "high_volatility"
                    else "discovery"
                )
                evidence_snapshot = _strategy_evidence(
                    context, flow or None, quote_volume
                )
                signals = build_abcs_signals(
                    symbol, timeframe, context[timeframe],
                    min_quality_score=min_quality_score,
                    # The next bar open is the first price observable after this closed signal bar.
                    # Do not reuse the signal close as both confirmation and live-price evidence.
                    live_price=_next_bar_open(candles, index),
                    context_candles=context,
                    order_flow=flow or None,
                    quote_volume_usdt=quote_volume,
                    scanner_role=scanner_role,
                    precomputed_evidence=evidence_snapshot,
                )
                for variant, signal in _replay_variant_signals(signals).items():
                    signal_counts[variant] += 1
                    if index < next_allowed[variant]:
                        continue
                    if not _replay_variant_allowed(variant, signal):
                        continue
                    fingerprint = _plan_fingerprint(signal)
                    pending = pending_near[variant]
                    if pending and (
                        fingerprint != pending["fingerprint"]
                        or index - pending["index"] > 4
                    ):
                        near_ready_expired[variant] += 1
                        pending_near[variant] = None
                        pending = None
                    if signal.near_ready and fingerprint is not None:
                        if pending is None:
                            near_ready_counts[variant] += 1
                            pending_near[variant] = {
                                "index": index, "fingerprint": fingerprint,
                            }
                    if not signal.ready or not signal.plan:
                        continue
                    pending = pending_near[variant]
                    if pending and fingerprint == pending["fingerprint"]:
                        near_ready_conversions[variant] += 1
                        pending_near[variant] = None
                    scenario_trades = {}
                    for scenario, (fee_bps, slip_bps) in cost_scenarios.items():
                        scenario_trades[scenario] = simulate_trade_path(
                            candles[index + 1:],
                            variant=variant,
                            symbol=symbol,
                            timeframe=timeframe,
                            signal_candle_open_ms=int(current["timestamp"]),
                            direction=signal.direction,
                            plan=signal.plan,
                            regime=signal.regime,
                            scanner=scanner,
                            strategy_ids=signal.strategy_ids,
                            quality_score=signal.quality_score,
                            readiness_score=signal.readiness_score,
                            plan_risk_reward=(
                                float(signal.plan["risk_reward"])
                                if signal.plan else None
                            ),
                            fee_bps_per_side=fee_bps,
                            slippage_bps_per_side=slip_bps,
                            max_bars=max_bars,
                        )
                        trades_by_cost[scenario].append(scenario_trades[scenario])
                    trade = scenario_trades["base"]
                    trades.append(trade)
                    next_allowed[variant] = index + max(1, trade.bars_held)

                # True isolated ablation: every variant gets its own signal and
                # cooldown stream, while reusing the exact evidence snapshot.
                evidence_items = evidence_snapshot[0]
                families = sorted({item.family for item in evidence_items})
                strategies = sorted({item.strategy for item in evidence_items})
                ablation_specs: list[tuple[str, dict[str, set[str]]]] = []
                ablation_specs.extend(
                    (f"family:{family}", {"enabled_families": {family}})
                    for family in families
                )
                ablation_specs.extend(
                    (f"strategy:{strategy}", {"enabled_strategies": {strategy}})
                    for strategy in strategies
                )
                ablation_specs.extend(
                    (
                        f"family_combo:{left}+{right}",
                        {"enabled_families": {left, right}},
                    )
                    for left, right in combinations(families, 2)
                )
                for label, filters in ablation_specs:
                    if index < ablation_next_allowed.get(label, 0):
                        continue
                    isolated = build_abcs_signals(
                        symbol, timeframe, context[timeframe],
                        min_quality_score=min_quality_score,
                        live_price=_next_bar_open(candles, index),
                        context_candles=context,
                        order_flow=flow or None,
                        quote_volume_usdt=quote_volume,
                        scanner_role=scanner_role,
                        precomputed_evidence=evidence_snapshot,
                        include_baseline=False,
                        **filters,
                    )["C"]
                    if not isolated.ready or not isolated.plan:
                        continue
                    isolated_trade = simulate_trade_path(
                        candles[index + 1:],
                        variant=label,
                        symbol=symbol,
                        timeframe=timeframe,
                        signal_candle_open_ms=int(current["timestamp"]),
                        direction=isolated.direction,
                        plan=isolated.plan,
                        regime=isolated.regime,
                        scanner=scanner,
                        strategy_ids=isolated.strategy_ids,
                        fee_bps_per_side=fee_bps_per_side,
                        slippage_bps_per_side=slippage_bps_per_side,
                        max_bars=max_bars,
                    )
                    ablation_trades.append(isolated_trade)
                    ablation_next_allowed[label] = index + max(1, isolated_trade.bars_held)

    dataset_start, train_end, validation_end, dataset_end = (
        _chronological_boundaries(candles_by_symbol)
    )
    split_trades = _chronological_trade_splits(
        trades, train_end, validation_end
    )
    splits = {
        name: compare_variants(rows, risk_per_trade_pct=risk_per_trade_pct)
        for name, rows in split_trades.items()
    }

    strategy_ids = sorted({
        strategy_id for trade in trades for strategy_id in trade.strategy_ids
    })
    by_strategy = {
        strategy_id: compare_variants(
            [trade for trade in trades if strategy_id in trade.strategy_ids],
            risk_per_trade_pct=risk_per_trade_pct,
        )
        for strategy_id in strategy_ids
    }
    manifest_path = dataset_dir / "manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists() else {}
    )
    return {
        "schema_version": 1,
        "experiment": (
            "A=current baseline; B=hybrid fixed weights; C=hybrid adaptive weights; "
            "D=B fixed weights with a training-derived high_volatility regime abstention"
        ),
        "variant_D_definition": {
            "base": "B fixed-weight hybrid signal stream",
            "rule": "Do not enter when the signal's classified market regime is high_volatility",
            "cooldown": "Independent D cooldown; filtered signals do not consume D cooldown",
            "safety": (
                "Research-only counterfactual. READY/HIGH gates, signal construction, "
                "and production behavior are unchanged."
            ),
            "selection_basis": (
                "Hypothesis motivated by negative high_volatility results in the "
                "training split; validation and OOS remain evaluation windows."
            ),
        },
        "cost_assumptions": {
            "fee_bps_per_side": fee_bps_per_side,
            "slippage_bps_per_side": slippage_bps_per_side,
            "risk_per_trade_pct_for_drawdown": risk_per_trade_pct,
        },
        "primary_metrics": compare_variants(
            trades, risk_per_trade_pct=risk_per_trade_pct
        ),
        "cost_sensitivity": {
            scenario: compare_variants(
                scenario_trades, risk_per_trade_pct=risk_per_trade_pct
            )
            for scenario, scenario_trades in trades_by_cost.items()
        },
        "by_strategy_attribution": by_strategy,
        "by_timeframe": _group_metrics(trades, "timeframe", risk_per_trade_pct),
        "by_regime": _group_metrics(trades, "regime", risk_per_trade_pct),
        "by_scanner": _group_metrics(trades, "scanner", risk_per_trade_pct),
        "chronological_splits": splits,
        "chronological_segment_diagnostics": _chronological_segment_diagnostics(
            trades, train_end, validation_end, risk_per_trade_pct
        ),
        "quality_threshold_sensitivity": _quality_threshold_sensitivity(
            trades, train_end, validation_end, risk_per_trade_pct,
            thresholds=tuple(sorted({75, 80, 85, 90, min_quality_score})),
        ),
        "chronological_split_boundaries": {
            "dataset_start_timestamp_ms": dataset_start,
            "train_end_timestamp_ms": train_end,
            "validation_end_timestamp_ms": validation_end,
            "dataset_end_timestamp_ms": dataset_end,
            "method": "Calendar-time 60/20/20 split over the full candle dataset span.",
        },
        "near_ready_events_not_counted_as_trades": near_ready_counts,
        "near_ready_conversions_to_ready": near_ready_conversions,
        "near_ready_expired_or_invalidated": near_ready_expired,
        "candidate_evaluations": signal_counts,
        "coverage": _coverage(
            candles_by_symbol, manifest.get("missing_archives", []),
            flows_by_symbol,
        ),
        "strategy_evidence_cooccurrence": by_strategy,
        "strategy_ablation": _ablation_report(
            ablation_trades, risk_per_trade_pct,
            train_end_ms=train_end,
            validation_end_ms=validation_end,
        ),
        "trade_count": len(trades),
        "trades": [trade.__dict__ for trade in trades],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run identical-snapshot A/B/C replay on a Binance Vision dataset"
    )
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("abcs-report.json"))
    parser.add_argument("--min-score", type=int, default=75)
    parser.add_argument("--fee-bps-per-side", type=float, default=5.0)
    parser.add_argument("--slippage-bps-per-side", type=float, default=3.0)
    parser.add_argument("--risk-per-trade-pct", type=float, default=1.0)
    parser.add_argument("--max-bars", type=int, default=500)
    args = parser.parse_args()
    report = run_replay(
        args.dataset_dir,
        min_quality_score=args.min_score,
        fee_bps_per_side=args.fee_bps_per_side,
        slippage_bps_per_side=args.slippage_bps_per_side,
        risk_per_trade_pct=args.risk_per_trade_pct,
        max_bars=args.max_bars,
    )
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps({
        "output": str(args.output),
        "trade_count": report["trade_count"],
        "metrics": report["primary_metrics"],
    }, indent=2))


if __name__ == "__main__":
    main()
