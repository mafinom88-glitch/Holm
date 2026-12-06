from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from typing import Any

import httpx

from holm.forward_market_data import (
    capture_cutoff_ms,
    fetch_closed_klines,
    fetch_next_bar_open,
)
from holm.forward_runner import evaluate_forward_snapshot, point_in_time_context

TIMEFRAMES = ("15m", "1h", "4h", "1d")
MIN_CONTEXT_CANDLES = 30
MAX_WORKERS = 8


class ForwardCycleError(RuntimeError):
    """Raised when any requested symbol/timeframe cannot be evaluated completely."""


def run_forward_cycle(
    assignments: dict[str, dict[str, str]],
    *,
    observed_at: datetime,
    run_id: str,
    source_sha: str,
    client: httpx.Client | None = None,
    candle_limit: int = 500,
    max_workers: int = MAX_WORKERS,
) -> dict[str, Any]:
    """Collect one point-in-time USD-M cycle and evaluate paired B/D candidates.

    Every timeframe uses its first subsequent candle open as entry evidence.
    The function is read-only and returns events; it does not persist or publish.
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

    def evaluate_symbol(
        symbol: str, assignment: dict[str, str]
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        candles: dict[str, list[dict[str, Any]]] = {}
        for timeframe in TIMEFRAMES:
            rows = fetch_closed_klines(
                symbol,
                timeframe,
                cutoff_ms=cutoff_ms,
                limit=candle_limit,
                client=http,
            )
            if len(rows) < MIN_CONTEXT_CANDLES:
                raise ValueError(
                    f"{symbol} {timeframe}: only {len(rows)} closed candles; "
                    f"{MIN_CONTEXT_CANDLES} required"
                )
            candles[timeframe] = rows

        events: list[dict[str, Any]] = []
        entry_prices: dict[str, float] = {}
        for timeframe in TIMEFRAMES:
            context = point_in_time_context(candles, timeframe)
            signal_candle = context[timeframe][-1]
            signal_close_ms = int(signal_candle["close_time"])
            entry_price = fetch_next_bar_open(
                symbol,
                timeframe,
                signal_close_ms=signal_close_ms,
                cutoff_ms=cutoff_ms,
                client=http,
            )
            if entry_price is None:
                raise ValueError(
                    f"{symbol} {timeframe}: first next-bar open is not observable"
                )
            entry_prices[timeframe] = entry_price
            events.extend(evaluate_forward_snapshot(
                symbol=symbol,
                timeframe=timeframe,
                candles=context,
                live_price=entry_price,
                observed_at=observed_utc,
                run_id=run_id,
                source_sha=source_sha,
                scanner=assignment["scanner"],
                scanner_role=assignment["scanner_role"],
            ))
        return symbol, events, {
            "timeframes": list(TIMEFRAMES),
            "closed_candles_per_timeframe": {
                timeframe: len(candles[timeframe]) for timeframe in TIMEFRAMES
            },
            "entry_observation_prices": entry_prices,
        }

    results: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(evaluate_symbol, symbol, assignment): symbol
                for symbol, assignment in normalized.items()
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    result_symbol, events, coverage = future.result()
                    results[result_symbol] = (events, coverage)
                except Exception as exc:
                    errors[symbol] = f"{type(exc).__name__}: {exc}"
        if errors:
            raise ForwardCycleError(
                "incomplete forward cycle; no partial result accepted: "
                + "; ".join(f"{symbol}={reason}" for symbol, reason in sorted(errors.items()))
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
        "coverage": {
            symbol: results[symbol][1] for symbol in sorted(results)
        },
    }
