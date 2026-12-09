from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from holm.analysis import analyze_candles
from holm.market_data import BinancePublicClient
from holm.plans import build_trade_plan
from holm.shadow_validation import validation_errors
from holm.specialists import audit_specialists

DEFAULT_SYMBOLS = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT",
    "XRPUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT",
)
TIMEFRAMES = ("15m", "1h", "4h", "1d")


def normalize_klines(raw_rows: list[list[Any]]) -> list[dict[str, float]]:
    """Convert Binance USD-M public klines to closed-bar specialist input."""
    rows: list[dict[str, float]] = []
    for item in raw_rows:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            continue
        try:
            rows.append({
                "timestamp": int(item[0]),
                "open": float(item[1]),
                "high": float(item[2]),
                "low": float(item[3]),
                "close": float(item[4]),
                "volume": float(item[5]),
                "close_time": int(item[6]) if len(item) > 6 else 0,
            })
        except (TypeError, ValueError, OverflowError):
            continue
    return rows


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    specialists: dict[str, dict[str, int]] = {}
    observed_total = 0
    abstained_total = 0
    conflicts = 0
    for record in records:
        audit = record["audit"]
        observed_total += int(audit["observed_count"])
        abstained_total += int(audit["abstained_count"])
        conflicts += int(audit["directional_conflict"])
        for result in audit["specialists"]:
            item = specialists.setdefault(
                result["name"], {"observed": 0, "abstained": 0}
            )
            item["observed" if result["status"] == "OBSERVED" else "abstained"] += 1
    data_status_counts: dict[str, int] = {}
    for record in records:
        status = str(record.get("data_status", "MISSING_STATUS"))
        data_status_counts[status] = data_status_counts.get(status, 0) + 1
    analysis_status_counts: dict[str, int] = {}
    plan_status_counts: dict[str, int] = {}
    order_flow_status_counts: dict[str, int] = {}
    for record in records:
        analysis_status = str(record.get("analysis", {}).get("status", "MISSING"))
        plan_status = str(record.get("plan_status", "MISSING"))
        flow_status = str(record.get("order_flow", {}).get("status", "MISSING"))
        analysis_status_counts[analysis_status] = analysis_status_counts.get(analysis_status, 0) + 1
        plan_status_counts[plan_status] = plan_status_counts.get(plan_status, 0) + 1
        order_flow_status_counts[flow_status] = order_flow_status_counts.get(flow_status, 0) + 1
    return {
        "snapshots": len(records),
        "data_status_counts": data_status_counts,
        "analysis_status_counts": analysis_status_counts,
        "plan_status_counts": plan_status_counts,
        "order_flow_status_counts": order_flow_status_counts,
        "specialists": specialists,
        "observed_results": observed_total,
        "abstained_results": abstained_total,
        "directional_conflict_snapshots": conflicts,
        "mode": "SHADOW_ONLY",
        "trading_or_signal_changes": False,
    }


async def run(symbols: list[str], output: Path) -> dict[str, Any]:
    started = time.monotonic()
    client = BinancePublicClient(timeout=12.0)
    semaphore = asyncio.Semaphore(8)
    records: list[dict[str, Any]] = []

    async def collect(symbol: str, timeframe: str) -> dict[str, Any]:
        async with semaphore:
            try:
                raw = await client.futures_klines(symbol, timeframe, 120)
                rows = normalize_klines(raw)
                now_ms = int(time.time() * 1000)
                duration_ms = {
                    "15m": 900_000, "1h": 3_600_000,
                    "4h": 14_400_000, "1d": 86_400_000,
                }[timeframe]
                closed = [
                    row for row in rows
                    if row["timestamp"] + duration_ms <= now_ms
                ]
                analysis = analyze_candles(symbol, closed, min_score=75)
                plan = (
                    build_trade_plan(analysis.direction, closed, timeframe)
                    if analysis.direction in {"BUY", "SELL"} and analysis.score >= 75
                    else None
                )
                # Keep diagnostics explicit: a missing plan or flow input must be
                # explainable from the report, not inferred from specialist abstentions.
                flow: dict[str, Any] | None = None
                flow_diagnostics: dict[str, Any] = {
                    "status": "NO_CLOSED_CANDLE",
                    "trade_count": 0,
                    "complete": False,
                    "total_volume": 0.0,
                    "delta_ratio": None,
                }
                # Evaluate order flow only across the latest fully closed candle.
                if closed:
                    start_ms = closed[-1]["timestamp"]
                    trades = await client.futures_aggregate_trades(
                        symbol, start_ms, start_ms + duration_ms - 1, limit=1000
                    )
                    if len(trades) < 1000:
                        buy_aggressive = sum(
                            float(item["q"]) for item in trades if item.get("m") is False
                        )
                        sell_aggressive = sum(
                            float(item["q"]) for item in trades if item.get("m") is True
                        )
                        total_volume = buy_aggressive + sell_aggressive
                        delta = buy_aggressive - sell_aggressive
                        flow = {
                            "complete": True,
                            "delta": delta,
                            "total_volume": total_volume,
                        }
                        flow_diagnostics = {
                            "status": "COMPLETE" if total_volume > 0 else "EMPTY_WINDOW",
                            "trade_count": len(trades),
                            "complete": True,
                            "total_volume": total_volume,
                            "delta_ratio": delta / total_volume if total_volume > 0 else None,
                        }
                    else:
                        # A full page may be truncated by Binance's 1,000-row cap.
                        flow = {"complete": False}
                        flow_diagnostics = {
                            "status": "POSSIBLY_TRUNCATED",
                            "trade_count": len(trades),
                            "complete": False,
                            "total_volume": None,
                            "delta_ratio": None,
                        }
                audit = audit_specialists(
                    closed, direction=analysis.direction, plan=plan, order_flow=flow
                )
                return {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "bars": len(closed),
                    "latest_closed_open_ms": closed[-1]["timestamp"] if closed else None,
                    "analysis": {
                        "direction": analysis.direction,
                        "score": analysis.score,
                        "quality": analysis.quality,
                        "status": analysis.status,
                        "evidence_count": len(analysis.evidence),
                    },
                    "plan_status": "BUILT" if plan is not None else (
                        "NOT_ELIGIBLE" if analysis.direction not in {"BUY", "SELL"}
                        or analysis.score < 75 else "BUILDER_RETURNED_NONE"
                    ),
                    "order_flow": flow_diagnostics,
                    "audit": audit,
                    "data_status": "OK" if len(closed) >= 51 else "INSUFFICIENT_CLOSED_BARS",
                }
            except Exception as exc:
                return {
                    "symbol": symbol, "timeframe": timeframe,
                    "bars": 0,
                    "analysis": {"direction": "UNKNOWN", "score": None, "status": "ERROR"},
                    "plan_status": "UNKNOWN",
                    "order_flow": {"status": "FETCH_ERROR", "trade_count": 0, "complete": False},
                    "audit": audit_specialists([]),
                    "data_status": "FETCH_ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }

    tasks = [
        collect(symbol.upper(), timeframe)
        for symbol in symbols for timeframe in TIMEFRAMES
    ]
    records = await asyncio.gather(*tasks)
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "source": "Binance USD-M Futures public klines and aggregate trades",
        "symbols": [item.upper() for item in symbols],
        "timeframes": list(TIMEFRAMES),
        "duration_seconds": round(time.monotonic() - started, 3),
        "summary": summarize(records),
        "records": records,
        "limitations": [
            "Shadow diagnostics only; no signal score, eligibility, Telegram, or trading writes.",
            "OHLCV specialists are evaluated on closed candles only.",
            "Order-flow uses aggregate trades from the latest closed candle; a full "
            "1,000-row page is marked incomplete to avoid truncated-flow votes.",
            "Risk-plan diagnostics reuse the production analysis and plan builder at "
            "the existing 75-point threshold; they do not change signal eligibility.",
            "This report is an evidence-coverage smoke test, not a "
            "profitability or win-rate validation.",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--output", default="specialist-shadow-report.json")
    args = parser.parse_args()
    symbols = [item.strip().upper() for item in args.symbols.split(",") if item.strip()]
    if not symbols or len(symbols) > 20:
        raise SystemExit("Provide between 1 and 20 symbols.")
    report = asyncio.run(run(symbols, Path(args.output)))
    print(json.dumps(report["summary"], indent=2, sort_keys=True))
    errors = validation_errors(
        report["records"], expected_snapshots=len(symbols) * len(TIMEFRAMES)
    )
    if errors:
        raise SystemExit("FAIL: " + "; ".join(errors))
    print("PASS: complete, data-qualified shadow matrix; no production side effects")


if __name__ == "__main__":
    main()
