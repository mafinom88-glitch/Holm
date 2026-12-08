from __future__ import annotations

from datetime import UTC, datetime
from math import isfinite
from typing import Any

from holm.forward_validation import build_candidate_events
from holm.hybrid import FAMILY_WEIGHTS, _strategy_evidence, evaluate_hybrid
from holm.hybrid_diagnostics import diagnose_evidence
from holm.research import TIMEFRAME_MS, build_abcs_signals


def point_in_time_context(
    candles: dict[str, list[dict[str, Any]]],
    signal_timeframe: str,
    signal_candle_open_ms: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Trim fetched closed candles to what was knowable at the signal candle close."""
    if signal_timeframe not in TIMEFRAME_MS:
        raise ValueError("unsupported timeframe")
    signal_rows = candles.get(signal_timeframe, [])
    if not signal_rows:
        raise ValueError("signal timeframe candles are required")
    if signal_candle_open_ms is None:
        signal_candle = max(signal_rows, key=lambda row: int(row["timestamp"]))
    else:
        matching = [
            row for row in signal_rows
            if int(row["timestamp"]) == int(signal_candle_open_ms)
        ]
        if not matching:
            raise ValueError("requested signal candle is missing")
        signal_candle = matching[0]
    signal_open_ms = int(signal_candle["timestamp"])
    signal_close_ms = int(
        signal_candle.get(
            "close_time", signal_open_ms + TIMEFRAME_MS[signal_timeframe] - 1
        )
    )
    context: dict[str, list[dict[str, Any]]] = {}
    for timeframe, rows in candles.items():
        if timeframe not in TIMEFRAME_MS:
            raise ValueError(f"unsupported context timeframe: {timeframe}")
        eligible = [
            row for row in rows
            if int(row.get(
                "close_time",
                int(row["timestamp"]) + TIMEFRAME_MS[timeframe] - 1,
            )) <= signal_close_ms
        ]
        eligible.sort(key=lambda row: int(row["timestamp"]))
        if len(eligible) < 30:
            if timeframe == signal_timeframe:
                raise ValueError("insufficient point-in-time signal candles")
            continue
        context[timeframe] = eligible
    if int(context[signal_timeframe][-1]["timestamp"]) != signal_open_ms:
        raise ValueError("signal candle is not available at its own close")
    return context



def _label_order_flow_availability(
    evidence: tuple[list[Any], list[str], str],
    order_flow_status: str,
) -> tuple[list[Any], list[str], str]:
    """Distinguish a successfully fetched empty trade window from missing data."""
    items, unavailable, regime = evidence
    if order_flow_status == "NO_TRADES":
        unavailable = [
            item for item in unavailable
            if item != "15m:true_order_flow_not_fetched"
        ]
        unavailable.append("15m:true_order_flow_no_trades")
    return items, unavailable, regime


def evaluate_forward_snapshot(
    *,
    symbol: str,
    timeframe: str,
    candles: dict[str, list[dict[str, Any]]],
    live_price: float,
    observed_at: datetime,
    run_id: str,
    source_sha: str,
    scanner: str,
    scanner_role: str,
    order_flow: dict[str, dict[str, float | int | bool]] | None = None,
    order_flow_source_sha256: str | None = None,
    order_flow_status: str = "NOT_REQUESTED",
    quote_volume_usdt: float | None = None,
    min_quality_score: int = 75,
) -> list[dict[str, Any]]:
    """Run frozen B/D logic using closed candles and the first next-bar open.

    The final signal-timeframe row is the signal candle. Every supplied candle
    must have closed by the UTC observation cutoff, preventing future data from
    entering either signal generation or the snapshot hash.
    """
    if timeframe not in TIMEFRAME_MS:
        raise ValueError("unsupported timeframe")
    if not symbol.endswith("USDT") or not symbol:
        raise ValueError("only USD-M USDT symbols are supported")
    if scanner_role not in {"major_liquidity", "high_volatility", "discovery"}:
        raise ValueError("unsupported scanner role")
    if not candles.get(timeframe):
        raise ValueError("signal timeframe candles are required")
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")

    cutoff_ms = int(observed_at.astimezone(UTC).timestamp() * 1000)
    signal_rows = candles[timeframe]
    signal_candle = signal_rows[-1]
    signal_open_ms = int(signal_candle["timestamp"])
    signal_close_ms = int(
        signal_candle.get(
            "close_time", signal_open_ms + TIMEFRAME_MS[timeframe] - 1
        )
    )
    if signal_close_ms > cutoff_ms:
        raise ValueError("future candle detected in forward snapshot")

    for context_tf, rows in candles.items():
        if context_tf not in TIMEFRAME_MS:
            raise ValueError(f"unsupported context timeframe: {context_tf}")
        if not rows:
            raise ValueError(f"empty context timeframe: {context_tf}")
        for row in rows:
            row_open = int(row["timestamp"])
            row_close = int(
                row.get(
                    "close_time", row_open + TIMEFRAME_MS[context_tf] - 1
                )
            )
            if row_open < 0 or row_close > signal_close_ms:
                raise ValueError("future candle detected in forward snapshot")
    if (
        not isinstance(live_price, (int, float))
        or not isfinite(float(live_price))
        or live_price <= 0
    ):
        raise ValueError("a valid first next-bar open price is required")

    evidence = _label_order_flow_availability(
        _strategy_evidence(candles, order_flow, quote_volume_usdt),
        order_flow_status,
    )
    signals = build_abcs_signals(
        symbol,
        timeframe,
        signal_rows,
        min_quality_score=min_quality_score,
        live_price=float(live_price),
        context_candles=candles,
        order_flow=order_flow,
        quote_volume_usdt=quote_volume_usdt,
        scanner_role=scanner_role,
        precomputed_evidence=evidence,
    )
    fixed_b = signals["B"]
    hybrid = evaluate_hybrid(
        candles,
        order_flow=order_flow,
        quote_volume_usdt=quote_volume_usdt,
        scanner_role=scanner_role,
        precomputed_evidence=evidence,
    )
    diagnostics = {
        "adaptive": diagnose_evidence(
            hybrid.evidence, hybrid.weights, hybrid.unavailable
        ),
        "fixed": diagnose_evidence(
            hybrid.evidence, FAMILY_WEIGHTS["default"], hybrid.unavailable
        ),
        "regime": hybrid.regime,
        "scanner_role": hybrid.scanner_role,
        "direction": hybrid.direction,
        "conflict": hybrid.conflict,
        "adaptive_quality_score": hybrid.adaptive_quality_score,
        "fixed_quality_score": hybrid.fixed_quality_score,
    }
    events = build_candidate_events(
        symbol=symbol,
        timeframe=timeframe,
        signal_candle_open_ms=signal_open_ms,
        observed_at=observed_at,
        run_id=run_id,
        source_sha=source_sha,
        scanner=scanner,
        candles=candles,
        fixed_b_signal=fixed_b,
        entry_observation_price=float(live_price),
        order_flow=order_flow,
        order_flow_source_sha256=order_flow_source_sha256,
        order_flow_status=order_flow_status,
        quote_volume_usdt=quote_volume_usdt,
    )
    for event in events:
        event["hybrid_diagnostics"] = diagnostics
    return events
