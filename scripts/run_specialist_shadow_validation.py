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
                # Binance USD-M kline field 9 is taker-buy base-asset volume.
                "taker_buy_volume": float(item[9]) if len(item) > 9 else None,
            })
        except (TypeError, ValueError, OverflowError):
            continue
    return rows


def build_shadow_diagnostic_plan(
    direction: str, candles: list[dict[str, Any]], timeframe: str
) -> dict[str, Any] | None:
    """Build a shadow diagnostic plan without applying signal-score eligibility."""
    if direction not in {"BUY", "SELL"}:
        return None
    return build_trade_plan(direction, candles, timeframe)


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    specialists: dict[str, dict[str, int]] = {}
    observed_total = 0
    abstained_total = 0
    conflicts = 0
    primary_conflict_snapshots = 0
    primary_conflict_total = 0
    primary_conflicts_by_specialist: dict[str, int] = {}
    for record in records:
        audit = record["audit"]
        observed_total += int(audit["observed_count"])
        abstained_total += int(audit["abstained_count"])
        conflicts += int(audit["directional_conflict"])
        primary_conflict_snapshots += int(audit.get("primary_direction_conflict", False))
        for conflict in audit.get("primary_direction_conflicts", []):
            primary_conflict_total += 1
            name = str(conflict.get("specialist", "UNKNOWN"))
            primary_conflicts_by_specialist[name] = primary_conflicts_by_specialist.get(name, 0) + 1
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
    specialist_abstention_reasons: dict[str, dict[str, int]] = {}
    for record in records:
        analysis_status = str(record.get("analysis", {}).get("status", "MISSING"))
        plan_status = str(record.get("plan_status", "MISSING"))
        flow_status = str(record.get("order_flow", {}).get("status", "MISSING"))
        analysis_status_counts[analysis_status] = analysis_status_counts.get(analysis_status, 0) + 1
        plan_status_counts[plan_status] = plan_status_counts.get(plan_status, 0) + 1
        order_flow_status_counts[flow_status] = order_flow_status_counts.get(flow_status, 0) + 1
        for specialist in record.get("audit", {}).get("specialists", []):
            if specialist.get("status") == "ABSTAIN":
                name = str(specialist.get("name", "UNKNOWN"))
                reason = str(specialist.get("evidence", "unspecified"))
                reasons = specialist_abstention_reasons.setdefault(name, {})
                reasons[reason] = reasons.get(reason, 0) + 1
    return {
        "snapshots": len(records),
        "data_status_counts": data_status_counts,
        "analysis_status_counts": analysis_status_counts,
        "plan_status_counts": plan_status_counts,
        "order_flow_status_counts": order_flow_status_counts,
        "specialist_abstention_reasons": specialist_abstention_reasons,
        "specialists": specialists,
        "observed_results": observed_total,
        "abstained_results": abstained_total,
        "directional_conflict_snapshots": conflicts,
        "primary_direction_conflict_snapshots": primary_conflict_snapshots,
        "primary_direction_conflict_count": primary_conflict_total,
        "primary_conflicts_by_specialist": primary_conflicts_by_specialist,
        "mode": "SHADOW_ONLY",
        "validation_scope": "DATA_COVERAGE_ONLY_NOT_PROFITABILITY_VALIDATION",
        "strategy_validation": "NOT_PERFORMED",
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
                # Build a plan diagnostically whenever direction is directional,
                # even below the signal threshold. This is shadow-only: it does not
                # change the production score, eligibility, Telegram, or trading.
                plan = build_shadow_diagnostic_plan(
                    analysis.direction, closed, timeframe
                )
                # Binance USD-M klines include taker-buy base volume (field 9),
                # which covers the full candle and avoids aggTrades' 1,000-row cap.
                flow: dict[str, Any] | None = None
                flow_diagnostics: dict[str, Any] = {
                    "status": "NO_CLOSED_CANDLE",
                    "source": "BINANCE_KLINE_TAKER_BUY_VOLUME",
                    "complete": False,
                    "total_volume": None,
                    "delta_ratio": None,
                }
                if closed:
                    candle = closed[-1]
                    total_volume = float(candle["volume"])
                    taker_buy_volume = candle.get("taker_buy_volume")
                    if (
                        taker_buy_volume is not None
                        and total_volume > 0
                        and 0 <= float(taker_buy_volume) <= total_volume
                    ):
                        buy_aggressive = float(taker_buy_volume)
                        delta = 2.0 * buy_aggressive - total_volume
                        flow = {
                            "complete": True,
                            "delta": delta,
                            "total_volume": total_volume,
                        }
                        flow_diagnostics = {
                            "status": "COMPLETE",
                            "source": "BINANCE_KLINE_TAKER_BUY_VOLUME",
                            "complete": True,
                            "total_volume": total_volume,
                            "taker_buy_volume": buy_aggressive,
                            "delta_ratio": delta / total_volume,
                        }
                    else:
                        flow_diagnostics = {
                            "status": "INVALID_OR_MISSING_KLINE_TAKER_BUY_VOLUME",
                            "source": "BINANCE_KLINE_TAKER_BUY_VOLUME",
                            "complete": False,
                            "total_volume": total_volume,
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
                    "plan_status": (
                        "BUILT_SHADOW_DIAGNOSTIC" if plan is not None else
                        "NO_DIRECTION" if analysis.direction not in {"BUY", "SELL"} else
                        "NO_STRUCTURAL_PLAN"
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
        "source": "Binance USD-M Futures public klines",
        "symbols": [item.upper() for item in symbols],
        "timeframes": list(TIMEFRAMES),
        "duration_seconds": round(time.monotonic() - started, 3),
        "summary": summarize(records),
        "records": records,
        "limitations": [
            "Shadow diagnostics only; no signal score, eligibility, Telegram, or trading writes.",
            "OHLCV specialists are evaluated on closed candles only.",
            "Order-flow uses Binance USD-M kline taker-buy base volume for the latest "
            "closed candle, avoiding aggregate-trade pagination truncation.",
            "Risk-plan diagnostics call the existing plan builder for directional "
            "analysis even below 75 points; this shadow-only diagnostic does not "
            "change the production score or signal eligibility.",
            "Primary-analysis versus specialist directional disagreements are "
            "reported separately from specialist-to-specialist conflicts.",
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
    print(
        "PASS: complete data-qualified shadow matrix; STRATEGY NOT VALIDATED; "
        "no production side effects"
    )


if __name__ == "__main__":
    main()
