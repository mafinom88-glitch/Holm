from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from math import isfinite
from typing import Any

import httpx

from holm.engine_runtime import discovery_engine_assignments
from holm.forward_market_data import (
    AggTradeBudget,
    capture_cutoff_ms,
    fetch_aggregate_trades,
    fetch_closed_klines,
    fetch_next_bar_open,
)
from holm.forward_runner import evaluate_forward_snapshot, point_in_time_context
from holm.hybrid import summarize_aggregate_trades
from holm.research import TIMEFRAME_MS
from holm.scanner import MAJOR_CRYPTO_PRIORITY

TIMEFRAMES = ("15m", "1h", "4h", "1d")
MIN_CONTEXT_CANDLES = 30
MAX_WORKERS = 8
AGG_TRADE_MAX_WEIGHT = 16000
AGG_TRADE_MAX_PAGES = 100
HIGH_VOLATILITY_LOOKBACK = 96
HIGH_VOLATILITY_TOP_N = 2
MAJOR_LIQUIDITY_SYMBOLS = tuple(MAJOR_CRYPTO_PRIORITY[:4])


class ForwardCycleError(RuntimeError):
    """Raised when any requested symbol/timeframe cannot be evaluated completely."""


def default_forward_assignments(
    symbols: list[str] | tuple[str, ...] | None = None,
) -> dict[str, dict[str, str]]:
    """Build the frozen 15-engine base assignment for the curated 20-market universe."""
    source = MAJOR_CRYPTO_PRIORITY if symbols is None else symbols
    universe = [str(symbol).strip().upper() for symbol in source]
    if not universe or len(universe) != len(set(universe)):
        raise ValueError("symbol universe must be non-empty and unique")
    if any(not symbol.endswith("USDT") or not symbol[:-4].isalnum() for symbol in universe):
        raise ValueError("only Binance USD-M USDT symbols are supported")
    major = set(MAJOR_LIQUIDITY_SYMBOLS)
    discovery = discovery_engine_assignments(
        [symbol for symbol in universe if symbol not in major]
    )
    return {
        symbol: (
            {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}
            if symbol in major
            else {"scanner": discovery[symbol], "scanner_role": "discovery"}
        )
        for symbol in universe
    }


def _high_volatility_assignments(
    candles_by_symbol: dict[str, dict[str, list[dict[str, Any]]]],
    major_symbols: set[str],
) -> dict[int, set[str]]:
    """Match the replay's top-two non-major 96-bar range assignment per 15m close."""
    candidates: dict[int, list[tuple[str, float]]] = {}
    for symbol, frames in candles_by_symbol.items():
        rows = frames.get("15m", [])
        for index in range(HIGH_VOLATILITY_LOOKBACK - 1, len(rows)):
            window = rows[index - HIGH_VOLATILITY_LOOKBACK + 1:index + 1]
            close = float(rows[index]["close"])
            if close <= 0 or not isfinite(close):
                continue
            high = max(float(row["high"]) for row in window)
            low = min(float(row["low"]) for row in window)
            range_pct = (high - low) / close * 100
            if not isfinite(range_pct):
                continue
            close_ms = int(rows[index]["close_time"])
            candidates.setdefault(close_ms, []).append((symbol, range_pct))
    assignments: dict[int, set[str]] = {}
    for close_ms, values in candidates.items():
        non_major = [
            (symbol, value) for symbol, value in values if symbol not in major_symbols
        ]
        non_major.sort(key=lambda item: (-item[1], item[0]))
        assignments[close_ms] = {
            symbol for symbol, _ in non_major[:HIGH_VOLATILITY_TOP_N]
        }
    return assignments


def run_forward_cycle(
    assignments: dict[str, dict[str, str]],
    *,
    observed_at: datetime,
    run_id: str,
    source_sha: str,
    client: httpx.Client | None = None,
    candle_limit: int = 500,
    max_workers: int = MAX_WORKERS,
    last_processed_ms: dict[str, dict[str, int]] | None = None,
    agg_trade_weight_per_minute: int = 1200,
) -> dict[str, Any]:
    """Collect a complete point-in-time USD-M cycle and evaluate paired B/D candidates.

    High-volatility roles are assigned per 15m close using the same top-two
    non-major 96-candle range rule as the frozen historical replay. Every
    timeframe uses its first subsequent candle open as entry evidence.
    """
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    if not run_id or not source_sha:
        raise ValueError("run_id and source_sha are required")
    if not assignments:
        raise ValueError("at least one symbol assignment is required")
    if not MIN_CONTEXT_CANDLES <= candle_limit <= 1500:
        raise ValueError(
            f"candle_limit must be between {MIN_CONTEXT_CANDLES} and 1500"
        )
    if not 1 <= max_workers <= MAX_WORKERS:
        raise ValueError(f"max_workers must be between 1 and {MAX_WORKERS}")
    if agg_trade_weight_per_minute <= 0:
        raise ValueError("aggregate-trade weight rate must be positive")

    normalized: dict[str, dict[str, str]] = {}
    for symbol, assignment in assignments.items():
        key = symbol.upper()
        if not key.endswith("USDT") or not key[:-4].isalnum():
            raise ValueError(f"unsupported USD-M symbol: {symbol}")
        if key in normalized:
            raise ValueError(f"duplicate symbol assignment: {key}")
        role = assignment.get("scanner_role", "")
        scanner = assignment.get("scanner", "")
        if role not in {"major_liquidity", "high_volatility", "discovery"} or not scanner:
            raise ValueError(f"invalid scanner assignment for {key}")
        normalized[key] = {"scanner": scanner, "scanner_role": role}

    cutoff_ms = capture_cutoff_ms(observed_at)
    observed_utc = observed_at.astimezone(UTC)
    owns_client = client is None
    http = client or httpx.Client(
        timeout=20.0,
        limits=httpx.Limits(max_connections=max_workers, max_keepalive_connections=max_workers),
    )
    agg_trade_budget = AggTradeBudget(
        max_weight=AGG_TRADE_MAX_WEIGHT,
        weight_per_minute=agg_trade_weight_per_minute
    )

    def collect_symbol(symbol: str) -> tuple[str, dict[str, list[dict[str, Any]]]]:
        candles: dict[str, list[dict[str, Any]]] = {}
        for timeframe in TIMEFRAMES:
            rows = fetch_closed_klines(
                symbol,
                timeframe,
                cutoff_ms=cutoff_ms,
                limit=candle_limit,
                client=http,
            )
            minimum = (
                HIGH_VOLATILITY_LOOKBACK
                if timeframe == "15m"
                and normalized[symbol]["scanner_role"] != "major_liquidity"
                else MIN_CONTEXT_CANDLES
            )
            if len(rows) < minimum:
                raise ValueError(
                    f"{symbol} {timeframe}: only {len(rows)} closed candles; "
                    f"{minimum} required"
                )
            for previous, current in zip(rows, rows[1:], strict=False):
                if int(current["timestamp"]) != (
                    int(previous["timestamp"]) + TIMEFRAME_MS[timeframe]
                ):
                    raise ValueError(f"{symbol} {timeframe}: missing context candle")
            if cutoff_ms - int(rows[-1]["close_time"]) > 2 * TIMEFRAME_MS[timeframe]:
                raise ValueError(f"{symbol} {timeframe}: latest closed candle is stale")
            candles[timeframe] = rows
        return symbol, candles

    def evaluate_symbol(
        symbol: str,
        candles: dict[str, list[dict[str, Any]]],
        base_assignment: dict[str, str],
        high_vol_roles: dict[int, set[str]],
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        events: list[dict[str, Any]] = []
        entry_prices: dict[str, float] = {}
        processed_boundaries: dict[str, int] = {}
        processed_counts: dict[str, int] = {}
        scanner_by_signal: dict[str, list[dict[str, Any]]] = {}
        flow_cache: dict[tuple[int, int], tuple[dict[str, Any] | None, str, str]] = {}
        prior_by_timeframe = (last_processed_ms or {}).get(symbol, {})
        for timeframe in TIMEFRAMES:
            prior_open = prior_by_timeframe.get(timeframe)
            if prior_open is None:
                signal_rows = [candles[timeframe][-1]]
            else:
                signal_rows = [
                    row for row in candles[timeframe]
                    if int(row["timestamp"]) > int(prior_open)
                ]
                if not signal_rows:
                    processed_boundaries[timeframe] = int(prior_open)
                    processed_counts[timeframe] = 0
                    scanner_by_signal[timeframe] = []
                    continue
                expected_open = int(prior_open) + TIMEFRAME_MS[timeframe]
                if int(signal_rows[0]["timestamp"]) != expected_open:
                    raise ValueError(
                        f"{symbol} {timeframe}: closed-candle gap after "
                        f"last processed timestamp {prior_open}"
                    )
                for previous, current in zip(
                    signal_rows, signal_rows[1:], strict=False
                ):
                    if int(current["timestamp"]) != (
                        int(previous["timestamp"]) + TIMEFRAME_MS[timeframe]
                    ):
                        raise ValueError(
                            f"{symbol} {timeframe}: missing closed signal candle"
                        )
                # Process the oldest outstanding candle; later candles remain queued
                # for the next serialized cycle and cannot be silently skipped.
                signal_rows = signal_rows[:1]

            processed_counts[timeframe] = 0
            scanner_by_signal[timeframe] = []
            for signal_row in signal_rows:
                signal_open_ms = int(signal_row["timestamp"])
                signal_close_ms = int(signal_row["close_time"])
                if base_assignment["scanner_role"] == "major_liquidity":
                    scanner, scanner_role = "major_liquidity", "major_liquidity"
                elif base_assignment["scanner_role"] == "high_volatility":
                    scanner, scanner_role = "high_volatility", "high_volatility"
                else:
                    if (
                        len(candles["15m"]) >= HIGH_VOLATILITY_LOOKBACK
                        and signal_close_ms not in high_vol_roles
                    ):
                        raise ValueError(
                            f"{symbol} {timeframe}: missing high-volatility role snapshot "
                            f"for signal close {signal_close_ms}"
                        )
                    if symbol in high_vol_roles.get(signal_close_ms, set()):
                        scanner, scanner_role = "high_volatility", "high_volatility"
                    else:
                        scanner, scanner_role = base_assignment["scanner"], "discovery"

                context = point_in_time_context(
                    candles, timeframe, signal_candle_open_ms=signal_open_ms
                )
                next_open_ms = signal_close_ms + 1
                next_candle = next(
                    (
                        row for row in candles[timeframe]
                        if int(row["timestamp"]) == next_open_ms
                    ),
                    None,
                )
                entry_price = (
                    float(next_candle["open"])
                    if next_candle is not None
                    else fetch_next_bar_open(
                        symbol,
                        timeframe,
                        signal_close_ms=signal_close_ms,
                        cutoff_ms=cutoff_ms,
                        client=http,
                    )
                )
                if entry_price is None:
                    if cutoff_ms < next_open_ms:
                        break
                    raise ValueError(
                        f"{symbol} {timeframe}: first next-bar open is missing"
                    )
                recent_15m = context.get("15m")
                if not recent_15m:
                    raise ValueError(
                        f"{symbol} {timeframe}: 15m context is required for frozen flow inputs"
                    )
                flow_candle = recent_15m[-1]
                flow_key = (
                    int(flow_candle["timestamp"]), int(flow_candle["close_time"])
                )
                if flow_key not in flow_cache:
                    trades = fetch_aggregate_trades(
                        symbol,
                        flow_key[0],
                        flow_key[1],
                        client=http,
                        budget=agg_trade_budget,
                        max_pages=AGG_TRADE_MAX_PAGES,
                    )
                    if trades is None:
                        raise ValueError(
                            f"{symbol} {timeframe}: aggregate-trade window incomplete "
                            "or cycle budget exhausted"
                        )
                    flow_hash = hashlib.sha256(
                        json.dumps(
                            trades, sort_keys=True, separators=(",", ":"),
                            ensure_ascii=False, allow_nan=False,
                        ).encode("utf-8")
                    ).hexdigest()
                    flow_summary = summarize_aggregate_trades(trades)
                    flow_status = "COMPLETE" if flow_summary is not None else "NO_TRADES"
                    flow_cache[flow_key] = (flow_summary, flow_hash, flow_status)
                flow_summary, flow_hash, flow_status = flow_cache[flow_key]
                order_flow = {"15m": flow_summary} if flow_summary is not None else None
                quote_volume_usdt = sum(
                    float(row.get("quote_volume", 0.0))
                    for row in recent_15m[-96:]
                )
                entry_prices[timeframe] = entry_price
                scanner_by_signal[timeframe].append({
                    "signal_candle_open_ms": signal_open_ms,
                    "scanner": scanner,
                    "scanner_role": scanner_role,
                })
                events.extend(evaluate_forward_snapshot(
                    symbol=symbol,
                    timeframe=timeframe,
                    candles=context,
                    live_price=entry_price,
                    observed_at=observed_utc,
                    run_id=run_id,
                    source_sha=source_sha,
                    scanner=scanner,
                    scanner_role=scanner_role,
                    order_flow=order_flow,
                    order_flow_source_sha256=flow_hash,
                    order_flow_status=flow_status,
                    quote_volume_usdt=quote_volume_usdt,
                ))
                processed_boundaries[timeframe] = signal_open_ms
                processed_counts[timeframe] += 1
            if timeframe not in processed_boundaries and prior_open is not None:
                processed_boundaries[timeframe] = int(prior_open)
        return symbol, events, {
            "timeframes": list(TIMEFRAMES),
            "closed_candles_per_timeframe": {
                timeframe: len(candles[timeframe]) for timeframe in TIMEFRAMES
            },
            "entry_observation_prices": entry_prices,
            "processed_signal_candle_open_ms": processed_boundaries,
            "processed_signal_count": processed_counts,
            "scanner_by_signal": scanner_by_signal,
        }

    collected: dict[str, dict[str, list[dict[str, Any]]]] = {}
    collection_errors: dict[str, str] = {}
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(collect_symbol, symbol): symbol
                for symbol in normalized
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    result_symbol, candles = future.result()
                    collected[result_symbol] = candles
                except Exception as exc:
                    collection_errors[symbol] = f"{type(exc).__name__}: {exc}"
        if collection_errors:
            raise ForwardCycleError(
                "incomplete forward cycle; no partial result accepted: "
                + "; ".join(
                    f"{symbol}={reason}"
                    for symbol, reason in sorted(collection_errors.items())
                )
            )

        major_symbols = {
            symbol for symbol, assignment in normalized.items()
            if assignment["scanner_role"] == "major_liquidity"
        }
        high_vol_roles = _high_volatility_assignments(collected, major_symbols)
        results: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
        evaluation_errors: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(
                    evaluate_symbol,
                    symbol,
                    collected[symbol],
                    normalized[symbol],
                    high_vol_roles,
                ): symbol
                for symbol in normalized
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    result_symbol, events, coverage = future.result()
                    results[result_symbol] = (events, coverage)
                except Exception as exc:
                    evaluation_errors[symbol] = f"{type(exc).__name__}: {exc}"
        if evaluation_errors:
            raise ForwardCycleError(
                "incomplete forward cycle; no partial result accepted: "
                + "; ".join(
                    f"{symbol}={reason}"
                    for symbol, reason in sorted(evaluation_errors.items())
                )
            )
    finally:
        if owns_client:
            http.close()

    ordered_events = [
        event
        for symbol in sorted(results)
        for event in results[symbol][0]
    ]
    return {
        "run_id": run_id,
        "source_sha": source_sha,
        "observed_at_utc": observed_utc.isoformat(),
        "cutoff_ms": cutoff_ms,
        "market": "BINANCE_USDM_FUTURES",
        "symbols_processed": len(results),
        "candidate_events": ordered_events,
        "processed_boundaries": {
            symbol: results[symbol][1]["processed_signal_candle_open_ms"]
            for symbol in sorted(results)
        },
        "coverage": {
            symbol: results[symbol][1] for symbol in sorted(results)
        },
    }

def capture_window_start_boundaries(
    assignments: dict[str, dict[str, str]],
    *,
    observed_at: datetime,
    client: httpx.Client | None = None,
    max_workers: int = MAX_WORKERS,
) -> dict[str, Any]:
    """Capture the last closed candle per symbol/timeframe as the untouched start boundary."""
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    if not assignments:
        raise ValueError("at least one symbol assignment is required")
    if not 1 <= max_workers <= MAX_WORKERS:
        raise ValueError(f"max_workers must be between 1 and {MAX_WORKERS}")
    normalized = {symbol.upper(): assignment for symbol, assignment in assignments.items()}
    if len(normalized) != len(assignments):
        raise ValueError("duplicate symbol assignment")
    for symbol, assignment in normalized.items():
        if not symbol.endswith("USDT") or not symbol[:-4].isalnum():
            raise ValueError(f"unsupported USD-M symbol: {symbol}")
        if (
            assignment.get("scanner_role")
            not in {"major_liquidity", "high_volatility", "discovery"}
            or not assignment.get("scanner")
        ):
            raise ValueError(f"invalid scanner assignment for {symbol}")

    cutoff_ms = capture_cutoff_ms(observed_at)
    observed_utc = observed_at.astimezone(UTC)
    owns_client = client is None
    http = client or httpx.Client(
        timeout=20.0,
        limits=httpx.Limits(max_connections=max_workers, max_keepalive_connections=max_workers),
    )

    def capture_symbol(symbol: str) -> tuple[str, dict[str, dict[str, int]]]:
        boundaries: dict[str, dict[str, int]] = {}
        for timeframe in TIMEFRAMES:
            rows = fetch_closed_klines(
                symbol, timeframe, cutoff_ms=cutoff_ms, limit=1, client=http
            )
            if not rows:
                raise ValueError(f"{symbol} {timeframe}: no closed start-boundary candle")
            latest = rows[-1]
            boundaries[timeframe] = {
                "signal_candle_open_ms": int(latest["timestamp"]),
                "signal_candle_close_ms": int(latest["close_time"]),
            }
        return symbol, boundaries

    boundaries: dict[str, dict[str, dict[str, int]]] = {}
    errors: dict[str, str] = {}
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(capture_symbol, symbol): symbol
                for symbol in normalized
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    result_symbol, result_boundaries = future.result()
                    boundaries[result_symbol] = result_boundaries
                except Exception as exc:
                    errors[symbol] = f"{type(exc).__name__}: {exc}"
        if errors:
            raise ForwardCycleError(
                "incomplete window-start boundary capture: "
                + "; ".join(f"{symbol}={reason}" for symbol, reason in sorted(errors.items()))
            )
    finally:
        if owns_client:
            http.close()

    return {
        "market": "BINANCE_USDM_FUTURES",
        "observed_at_utc": observed_utc.isoformat(),
        "cutoff_ms": cutoff_ms,
        "symbol_universe": sorted(normalized),
        "scanner_assignments": normalized,
        "timeframes": list(TIMEFRAMES),
        "boundaries": boundaries,
    }
