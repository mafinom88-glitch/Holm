from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import asdict
from datetime import UTC, datetime
from math import isfinite
from statistics import mean

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.coordinator import coordinate_hybrid_results
from holm.engine_runtime import (
    DISCOVERY_ENGINE_COUNT,
    DISCOVERY_ENGINE_NAMES,
    discovery_engine_assignments,
)
from holm.hybrid import evaluate_hybrid, summarize_aggregate_trades
from holm.market_data import BinancePublicClient
from holm.plans import build_trade_plan

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
# Curated established large-cap crypto assets. Membership is only a scan priority:
# Binance exchangeInfo remains the authority for whether a USD-M perpetual is tradable.
# This list is not a market-cap ranking and never overrides liquidity/data validation.
MAJOR_CRYPTO_PRIORITY = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "TRXUSDT", "LINKUSDT", "LTCUSDT",
    "BCHUSDT", "AVAXUSDT", "DOTUSDT", "TONUSDT", "SUIUSDT",
    "XLMUSDT", "ETCUSDT", "NEARUSDT", "UNIUSDT", "APTUSDT",
)
TIMEFRAMES = (
    ("15m", "15m", 900),
    ("1h", "1h", 3600),
    ("4h", "4h", 14400),
    ("1d", "1d", 86400),
)
TIMEFRAME_ORDER = ("15m", "1h", "4h", "1d")


def _combine_timeframes(
    symbol: str, market: str, analyses: dict[str, Analysis],
    candles_by_tf: dict[str, list[dict]], min_score: int,
    live_price: float | None = None,
    order_flow: dict[str, dict[str, float | int | bool]] | None = None,
    quote_volume_usdt: float | None = None,
    scanner_role: str = "discovery",
) -> Analysis:
    """Keep every timeframe independent; other frames are context, never a veto."""
    per_timeframe: dict[str, Analysis] = {}
    hybrid_by_timeframe = {
        timeframe: evaluate_hybrid(
            {timeframe: candles},
            order_flow={timeframe: (order_flow or {}).get(timeframe)}
            if (order_flow or {}).get(timeframe) else None,
            quote_volume_usdt=quote_volume_usdt,
            scanner_role=scanner_role,
        )
        for timeframe, candles in candles_by_tf.items()
    }
    overall_hybrid = evaluate_hybrid(
        candles_by_tf, order_flow=order_flow,
        quote_volume_usdt=quote_volume_usdt,
        scanner_role=scanner_role,
    )
    for timeframe in TIMEFRAME_ORDER:
        result = analyses.get(timeframe)
        candles = candles_by_tf.get(timeframe, [])
        if result is None:
            per_timeframe[timeframe] = Analysis(
                f"{symbol} {timeframe}", "NEUTRAL", 0, "LOW",
                cautions=["بيانات هذا الفريم غير متاحة؛ بقية الفريمات حُللت بشكل مستقل"],
                status="NO_DATA",
            )
            continue

        plan = None
        status = result.status
        cautions = list(result.cautions)
        if result.direction in {"BUY", "SELL"} and result.score >= min_score:
            plan = build_trade_plan(result.direction, candles, timeframe)
            if plan is None:
                status = "NO_SIGNAL"
                cautions.append(
                    "No valid timeframe-specific FVG retest plan with structural risk "
                    "and at least 1.5R"
                )
            else:
                status = "ALERT_CANDIDATE"
        else:
            status = "NO_SIGNAL"
        evidence = list(result.evidence)
        if plan and "fvg_low" in plan and "fvg_high" in plan:
            # Report the exact FVG used to construct this timeframe's entry zone,
            # not a different unfilled FVG found by the general evidence scanner.
            evidence = [
                note for note in evidence
                if not note.startswith(("Candidate bullish FVG ", "Candidate bearish FVG "))
            ]
            side = "bullish" if result.direction == "BUY" else "bearish"
            evidence.append(
                f"Selected {side} FVG {plan['fvg_low']:g}-{plan['fvg_high']:g}; "
                "used as the entry zone"
            )
        per_timeframe[timeframe] = Analysis(
            f"{symbol} {timeframe}", result.direction, result.score, result.quality,
            evidence, cautions, status, candles.copy(), plan,
            live_price=live_price,
            hybrid_result=(
                asdict(hybrid_by_timeframe[timeframe])
                if timeframe in hybrid_by_timeframe else None
            ),
        )

    primary = per_timeframe.get("1h") or next(iter(per_timeframe.values()))
    active = [
        item for item in per_timeframe.values()
        if item.status == "ALERT_CANDIDATE" and item.plan is not None
    ]
    average_score = mean(item.score for item in per_timeframe.values())
    score = min(100, int(max(average_score, max(
        (item.score for item in active), default=0
    ))))
    evidence = [
        f"{timeframe}: {note}"
        for timeframe in TIMEFRAME_ORDER
        for note in per_timeframe[timeframe].evidence[:3]
    ]
    cautions = [
        f"{timeframe}: {note}"
        for timeframe in TIMEFRAME_ORDER
        for note in per_timeframe[timeframe].cautions[:2]
    ]
    directions = {item.direction for item in per_timeframe.values()
                  if item.direction in {"BUY", "SELL"}}
    if len(directions) > 1:
        cautions.append(
            "Different timeframes show opposing opportunities; each setup "
            "is evaluated independently"
        )
    if not active:
        cautions.append("No timeframe currently has a complete valid setup")
    cautions.append("Probabilistic analysis, not a guarantee or execution instruction")
    chart_source = per_timeframe["1h"] if per_timeframe["1h"].chart_data else None
    display_symbol = symbol
    return Analysis(
        f"{display_symbol} {market}", primary.direction, score,
        "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW",
        evidence, cautions, "ALERT_CANDIDATE" if active else "NO_SIGNAL",
        chart_source.chart_data if chart_source else [],
        primary.plan,
        per_timeframe,
        live_price=live_price,
        hybrid_result=asdict(overall_hybrid),
    )


def _invalid_frame(symbol: str, timeframe: str, quality: str, reason: str) -> Analysis:
    return Analysis(
        f"{symbol} {timeframe}", "NEUTRAL", 0, quality,
        cautions=[reason], status=quality,
    )


async def analyze_crypto(
    client: BinancePublicClient, symbol: str, min_score: int = 75,
    settings: Settings | None = None, scanner_role: str = "discovery"
) -> Analysis:
    async def fetch(interval: str) -> list:
        return await client.futures_klines(symbol, interval, 200)

    async def fetch_live_price() -> float:
        ticker = await client.futures_ticker(symbol)
        return float(ticker["price"])

    market_results = await asyncio.gather(
        *(fetch(interval) for _, interval, _ in TIMEFRAMES),
        fetch_live_price(), return_exceptions=True,
    )
    rows_by_tf = market_results[:-1]
    live_price_result = market_results[-1]
    live_price = None
    if not isinstance(live_price_result, BaseException):
        try:
            candidate_price = float(live_price_result)
            if isfinite(candidate_price) and candidate_price > 0:
                live_price = candidate_price
        except (TypeError, ValueError):
            pass
    else:
        log.warning("Unable to fetch live price for %s: %s", symbol, live_price_result)
    analyses: dict[str, Analysis] = {}
    candles_by_tf: dict[str, list[dict]] = {}
    for (timeframe, _, seconds), rows in zip(TIMEFRAMES, rows_by_tf, strict=True):
        if isinstance(rows, Exception):
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "DATA_ERROR", "Market data request failed for this timeframe"
            )
            log.warning("Unable to fetch %s %s candles: %s", symbol, timeframe, rows)
            continue
        try:
            candles = _closed_candles(
                client.normalize_klines(rows), seconds
            )
        except Exception:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "INVALID_DATA", "Candle normalization failed"
            )
            continue
        if len(candles) < 30:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "INSUFFICIENT_DATA", f"Not enough {timeframe} candles"
            )
            continue
        candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
        age = (datetime.now(UTC) - candle_time).total_seconds()
        if age < -60:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "FUTURE_DATA",
                f"Latest {timeframe} candle has a future timestamp"
            )
            continue
        if age > seconds * 2:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "STALE_DATA",
                f"Latest {timeframe} candle is stale ({int(age)} seconds old)"
            )
            continue
        candles_by_tf[timeframe] = candles
        analyses[timeframe] = analyze_candles(symbol, candles, min_score)
    order_flow: dict[str, dict[str, float | int | bool]] = {}
    entry_candles = candles_by_tf.get("15m")
    quote_volume = getattr(client, "quote_volume_by_symbol", {}).get(symbol)
    preliminary = evaluate_hybrid(
        candles_by_tf, quote_volume_usdt=quote_volume,
        scanner_role=scanner_role,
    )
    entry_analysis = analyses.get("15m")
    order_flow_candidate = (
        entry_candles is not None
        and (
            (entry_analysis is not None and entry_analysis.score >= min_score)
            or preliminary.fixed_quality_score >= min_score
            or preliminary.adaptive_quality_score >= min_score
        )
    )
    fetch_trades = getattr(client, "futures_aggregate_trades", None)
    if order_flow_candidate and callable(fetch_trades):
        start_ms = int(entry_candles[-1]["timestamp"])
        try:
            rows = await fetch_trades(
                symbol, start_ms, start_ms + 900_000 - 1,
            )
            summary = summarize_aggregate_trades(rows) if rows is not None else None
            if summary is not None:
                order_flow["15m"] = summary
        except Exception as exc:
            log.warning(
                "Aggregate-trade enrichment unavailable for %s: %s",
                symbol, type(exc).__name__,
            )
    market = "Futures"
    return _combine_timeframes(
        symbol, market, analyses, candles_by_tf, min_score, live_price,
        order_flow, quote_volume,
    )


def _closed_candles(
    candles: list[dict], timeframe_seconds: int, now_ms: int | None = None
) -> list[dict]:
    """Return only candles whose full timeframe has elapsed; never analyze a live bar."""
    current_ms = int(datetime.now(UTC).timestamp() * 1000) if now_ms is None else now_ms
    duration_ms = timeframe_seconds * 1000
    return [
        candle for candle in candles
        if int(candle["timestamp"]) + duration_ms <= current_ms
    ]


async def scan_watchlist(client: BinancePublicClient, settings: Settings) -> list[Analysis]:
    """Scan the core Binance USD-M Futures watchlist only."""
    results: list[Analysis] = []
    for symbol in DEFAULT_CRYPTO_WATCHLIST:
        try:
            results.append(await analyze_crypto(
                client, symbol, settings.min_signal_score, settings
            ))
        except Exception:
            log.exception("Futures market scan failed for %s", symbol)
    return results


def _discovery_engine_for_symbol(
    symbol: str, assignments: dict[str, str] | None = None
) -> str:
    """Resolve a symbol to one of the 13 balanced discovery shards."""
    normalized = symbol.upper()
    if assignments and normalized in assignments:
        return assignments[normalized]
    bucket = hashlib.sha256(normalized.encode("utf-8")).digest()[0] % DISCOVERY_ENGINE_COUNT
    return f"discovery_{bucket + 1:02d}"


def _select_discovery_batch(
    remainder: list[tuple[str, str]],
    slots: int,
    cursor: int,
    assignments: dict[str, str],
) -> list[tuple[str, str]]:
    """Take one symbol per discovery shard first, then fill remaining slots fairly."""
    if slots <= 0 or not remainder:
        return []
    start = cursor % len(remainder)
    ordered = remainder[start:] + remainder[:start]
    by_engine: dict[str, list[tuple[str, str]]] = {
        name: [] for name in DISCOVERY_ENGINE_NAMES
    }
    for item in ordered:
        engine = assignments.get(item[1].upper())
        if engine in by_engine:
            by_engine[engine].append(item)
    for group in by_engine.values():
        group.sort(key=lambda item: item[1])

    selected: list[tuple[str, str]] = []
    rotation = cursor % len(DISCOVERY_ENGINE_NAMES)
    engine_order = (
        DISCOVERY_ENGINE_NAMES[rotation:] + DISCOVERY_ENGINE_NAMES[:rotation]
    )
    group_cycle = cursor
    for engine in engine_order:
        group = by_engine[engine]
        if group:
            selected.append(group[group_cycle % len(group)])
            if len(selected) >= slots:
                return selected[:slots]

    for item in ordered:
        if item not in selected:
            selected.append(item)
            if len(selected) >= slots:
                break
    return selected


def _prioritize_universe(universe: list, preferred: tuple | list) -> list:
    """Put core markets first while preserving the provider order of all others."""
    available = set(universe)
    ordered = []
    seen = set()
    for item in preferred:
        if item in available and item not in seen:
            ordered.append(item)
            seen.add(item)
    for item in universe:
        if item not in seen:
            ordered.append(item)
            seen.add(item)
    return ordered


async def scan_market_universe_batch(
    client: BinancePublicClient, settings: Settings, cursor: int = 0,
    batch_size: int = 19, engine_registry=None,
) -> tuple[list[Analysis], int, list[tuple[str, str]]]:
    """Coordinate specialized and discovery engines over one bounded scan batch."""
    universe = await client.tradable_universe(
        min_quote_volume_usdt=settings.min_futures_quote_volume_usdt,
        min_listing_age_days=settings.min_listing_age_days,
        max_symbols=settings.max_futures_symbols,
    )
    if not universe:
        return [], 0, []

    available = set(universe)
    preferred = [
        ("futures", symbol) for symbol in MAJOR_CRYPTO_PRIORITY
        if ("futures", symbol) in available
    ]
    count = min(max(batch_size, 1), len(universe))
    major_slots = min(4, len(preferred), count)
    selected_major = preferred[:major_slots]
    selected_major_set = set(selected_major)
    volatility = [
        ("futures", symbol)
        for symbol in getattr(client, "volatility_priority", [])
        if ("futures", symbol) in available
        and ("futures", symbol) not in selected_major_set
    ]
    volatility_slots = min(2, len(volatility), count - major_slots)
    discovery_slots = count - major_slots - volatility_slots
    selected_volatility = [
        volatility[(cursor // max(discovery_slots, 1) * max(volatility_slots, 1) + offset)
                   % len(volatility)]
        for offset in range(volatility_slots)
    ] if volatility and volatility_slots else []

    selected = set(selected_major) | set(selected_volatility)
    remainder = [item for item in universe if item not in selected]
    # Assign the full non-major universe, including currently reserved
    # high-volatility symbols, so a symbol's discovery shard never changes
    # merely because it moves into or out of this cycle's volatility slots.
    discovery_assignments = discovery_engine_assignments(
        [item[1] for item in universe if item not in selected_major_set]
    )
    discovery_batch = _select_discovery_batch(
        remainder, discovery_slots, cursor, discovery_assignments
    )
    batch_with_engines = [
        (item, "major_liquidity") for item in selected_major
    ] + [
        (item, "high_volatility") for item in selected_volatility
    ] + [
        (
            item,
            _discovery_engine_for_symbol(item[1], discovery_assignments),
        )
        for item in discovery_batch
    ]
    # Keep a monotonic cycle cursor; selection applies modulo only when indexing.
    # This lets discovery shards rotate inside each shard without losing cycle position.
    next_cursor = cursor + 1 if discovery_batch else cursor

    async def analyze_one(item: tuple[str, str], engine_name: str):
        market, symbol = item
        started = engine_registry.start(engine_name) if engine_registry else None
        try:
            async with asyncio.timeout(settings.analysis_timeout_seconds):
                role = (
                    "major_liquidity" if engine_name == "major_liquidity"
                    else "high_volatility" if engine_name == "high_volatility"
                    else "discovery"
                )
                result = await analyze_crypto(
                    client, symbol, settings.min_signal_score, settings,
                    scanner_role=role,
                )
            result.scanner_engine = engine_name
            for frame in result.timeframe_analyses.values():
                frame.scanner_engine = engine_name
            if engine_registry and started is not None:
                engine_registry.success(engine_name, started, items=1)
            return result
        except Exception as exc:
            if engine_registry and started is not None:
                engine_registry.failure(engine_name, started, exc)
            if isinstance(exc, TimeoutError):
                log.warning(
                    "Analysis budget exceeded (%ss) for %s (%s)",
                    settings.analysis_timeout_seconds, symbol, market,
                )
            else:
                log.exception("Autonomous scan failed for %s (%s)", symbol, market)
            return None

    worker_count = min(
        max(1, int(settings.scan_worker_count)),
        max(1, len(batch_with_engines)),
    )
    semaphore = asyncio.Semaphore(worker_count)

    async def bounded_analyze(item: tuple[str, str], engine_name: str):
        async with semaphore:
            return await analyze_one(item, engine_name)

    scanned = await asyncio.gather(*(
        bounded_analyze(item, engine_name)
        for item, engine_name in batch_with_engines
    ))
    results = [result for result in scanned if result is not None]
    coordinated = coordinate_hybrid_results(results)
    for result in results:
        result.coordinator_result = {
            timeframe: coordinated[(result.symbol.upper(), timeframe)]
            for timeframe in result.timeframe_analyses
            if (result.symbol.upper(), timeframe) in coordinated
        }
        for timeframe, frame in result.timeframe_analyses.items():
            frame.coordinator_result = coordinated.get(
                (result.symbol.upper(), timeframe)
            )
    return results, next_cursor, universe


