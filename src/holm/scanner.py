from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from math import isfinite
from statistics import mean

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.fx_data import TwelveDataClient
from holm.market_data import BinancePublicClient
from holm.plans import build_trade_plan

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
DEFAULT_FX_WATCHLIST = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD")
TIMEFRAMES = (
    ("15m", "15m", 900),
    ("1h", "1h", 3600),
    ("4h", "4h", 14400),
    ("1d", "1d", 86400),
)
FX_TIMEFRAMES = (
    ("15m", "15min", 900),
    ("1h", "1h", 3600),
    ("4h", "4h", 14400),
    ("1d", "1day", 86400),
)
TIMEFRAME_ORDER = ("15m", "1h", "4h", "1d")


def _combine_timeframes(
    symbol: str, market: str, analyses: dict[str, Analysis],
    candles_by_tf: dict[str, list[dict]], min_score: int,
    live_price: float | None = None,
) -> Analysis:
    """Keep every timeframe independent; other frames are context, never a veto."""
    per_timeframe: dict[str, Analysis] = {}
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
    display_symbol = "XAU/USD" if symbol == "XAUUSD" else symbol
    return Analysis(
        f"{display_symbol} {market}", primary.direction, score,
        "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW",
        evidence, cautions, "ALERT_CANDIDATE" if active else "NO_SIGNAL",
        chart_source.chart_data if chart_source else [],
        primary.plan,
        per_timeframe,
        live_price=live_price,
    )


def _invalid_frame(symbol: str, timeframe: str, quality: str, reason: str) -> Analysis:
    return Analysis(
        f"{symbol} {timeframe}", "NEUTRAL", 0, quality,
        cautions=[reason], status=quality,
    )


async def analyze_crypto(
    client: BinancePublicClient, symbol: str, min_score: int = 75,
    settings: Settings | None = None, futures: bool = False
) -> Analysis:
    async def fetch(interval: str) -> list:
        return await (
            client.futures_klines(symbol, interval, 200) if futures
            else client.spot_klines(symbol, interval, 200)
        )

    async def fetch_live_price() -> float:
        ticker = await (
            client.futures_ticker(symbol) if futures else client.spot_ticker(symbol)
        )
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
    market = "Futures" if futures else "Spot"
    return _combine_timeframes(
        symbol, market, analyses, candles_by_tf, min_score, live_price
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


def _exclude_future_daily_candles(
    candles: list[dict], now_ms: int | None = None
) -> list[dict]:
    """Ignore an unfinished/provider-misdated daily bar; never analyze future data."""
    cutoff_ms = (
        int(datetime.now(UTC).timestamp() * 1000) + 60_000
        if now_ms is None else now_ms + 60_000
    )
    return [candle for candle in candles if int(candle["timestamp"]) <= cutoff_ms]


async def analyze_fx(
    client: TwelveDataClient, symbol: str, min_score: int = 75
) -> Analysis:
    market_results = await asyncio.gather(
        *(
            client.time_series(symbol, provider_interval, 200)
            for _, provider_interval, _ in FX_TIMEFRAMES
        ),
        client.price(symbol),
        return_exceptions=True,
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
        log.warning("Unable to fetch live FX price for %s: %s", symbol, live_price_result)
    analyses: dict[str, Analysis] = {}
    candles_by_tf: dict[str, list[dict]] = {}
    for (timeframe, _, seconds), rows in zip(FX_TIMEFRAMES, rows_by_tf, strict=True):
        if isinstance(rows, BaseException):
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "DATA_ERROR", "FX provider request failed for this timeframe"
            )
            log.warning("Unable to fetch FX %s %s candles: %s", symbol, timeframe, rows)
            continue
        candles = _closed_candles(rows, seconds)
        if timeframe == "1d":
            candles = _exclude_future_daily_candles(candles)
            if not candles:
                analyses[timeframe] = _invalid_frame(
                    symbol, timeframe, "FUTURE_DATA",
                    "No valid completed daily FX candle; future data excluded"
                )
                continue
        if len(candles) < 30:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "INSUFFICIENT_DATA",
                f"Not enough {timeframe} FX candles"
            )
            continue
        candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
        age = (datetime.now(UTC) - candle_time).total_seconds()
        if age < -60:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "FUTURE_DATA",
                f"Latest {timeframe} FX candle has a future timestamp"
            )
            continue
        if age > seconds * 2:
            analyses[timeframe] = _invalid_frame(
                symbol, timeframe, "STALE_DATA",
                f"Latest {timeframe} FX candle is stale ({int(age)} seconds old)"
            )
            continue
        candles_by_tf[timeframe] = candles
        analyses[timeframe] = analyze_candles(
            symbol, candles, min_score, volume_is_real=False
        )
    return _combine_timeframes(
        symbol, "FX data feed", analyses, candles_by_tf, min_score, live_price
    )


async def scan_watchlist(client: BinancePublicClient, settings: Settings) -> list[Analysis]:
    results: list[Analysis] = []
    for symbol in DEFAULT_CRYPTO_WATCHLIST:
        for futures in (False, True):
            try:
                results.append(await analyze_crypto(
                    client, symbol, settings.min_signal_score, settings, futures
                ))
            except Exception:
                log.exception("Market scan failed for %s (%s)", symbol,
                              "Futures" if futures else "Spot")
    return results


async def scan_fx_watchlist(
    client: TwelveDataClient, settings: Settings
) -> list[Analysis]:
    results: list[Analysis] = []
    for symbol in DEFAULT_FX_WATCHLIST:
        try:
            results.append(await analyze_fx(client, symbol, settings.min_signal_score))
        except Exception:
            log.exception("FX scan failed for %s", symbol)
    return results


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
    batch_size: int = 12,
) -> tuple[list[Analysis], int, list[tuple[str, str]]]:
    """Scan a rotating slice of the complete active Binance crypto universe."""
    universe = await client.tradable_universe()
    if not universe:
        return [], 0, []
    priority = [
        (market, symbol)
        for symbol in DEFAULT_CRYPTO_WATCHLIST
        for market in ("spot", "futures")
    ]
    ordered_universe = _prioritize_universe(universe, priority)
    preferred = [item for item in priority if item in set(universe)]
    preferred_set = set(preferred)
    remainder = [item for item in ordered_universe if item not in preferred_set]
    count = min(max(batch_size, 1), len(ordered_universe))

    if (
        preferred and remainder and count > 1 and count < len(ordered_universe)
        and count - min(2, max(1, count // 6), len(preferred), count - 1) <= len(remainder)
    ):
        # Reserve two of twelve slots for core markets on every cycle. Rotate
        # through the core list independently while the remaining slots keep
        # advancing through the complete long-tail universe.
        priority_slots = min(2, max(1, count // 6), len(preferred), count - 1)
        remainder_slots = count - priority_slots
        cycle = cursor // remainder_slots
        priority_start = (cycle * priority_slots) % len(preferred)
        remainder_start = cursor % len(remainder)
        batch = [
            preferred[(priority_start + offset) % len(preferred)]
            for offset in range(priority_slots)
        ]
        batch.extend(
            remainder[(remainder_start + offset) % len(remainder)]
            for offset in range(min(remainder_slots, len(remainder)))
        )
        next_cursor = cursor + remainder_slots
    else:
        start = cursor % len(ordered_universe)
        batch = [
            ordered_universe[(start + offset) % len(ordered_universe)]
            for offset in range(count)
        ]
        next_cursor = (start + count) % len(ordered_universe)

    results: list[Analysis] = []
    for market, symbol in batch:
        try:
            results.append(await analyze_crypto(
                client, symbol, settings.min_signal_score, settings,
                futures=(market == "futures"),
            ))
        except Exception:
            log.exception("Autonomous scan failed for %s (%s)", symbol, market)
    return results, next_cursor, universe


async def scan_fx_universe_batch(
    client: TwelveDataClient, settings: Settings, cursor: int = 0,
    batch_size: int = 1,
) -> tuple[list[Analysis], int, list[str]]:
    """Scan all provider FX pairs while revisiting core pairs every six scan slots."""
    symbols = await client.available_forex_symbols()
    if not symbols:
        return [], 0, []
    ordered_symbols = _prioritize_universe(symbols, DEFAULT_FX_WATCHLIST)
    preferred = [item for item in DEFAULT_FX_WATCHLIST if item in set(symbols)]
    preferred_set = set(preferred)
    remainder = [item for item in ordered_symbols if item not in preferred_set]
    count = min(max(batch_size, 1), len(ordered_symbols))

    # Reserve one in every six scan slots for a core FX/metal pair. The other
    # five slots keep advancing through the complete provider universe. The
    # cursor is a durable schedule position, not merely a position in the list.
    first_priority = ((cursor + 5) // 6) * 6
    priority_slots = (
        0 if first_priority >= cursor + count
        else 1 + (cursor + count - 1 - first_priority) // 6
    )
    remainder_slots = count - priority_slots
    use_weighted_schedule = (
        preferred and remainder and count < len(ordered_symbols)
        and len(preferred) >= priority_slots
        and len(remainder) >= remainder_slots
    )

    if use_weighted_schedule:
        batch = []
        for tick in range(cursor, cursor + count):
            if tick % 6 == 0:
                batch.append(preferred[(tick // 6) % len(preferred)])
            else:
                remainder_index = tick - ((tick + 5) // 6)
                batch.append(remainder[remainder_index % len(remainder)])
        next_cursor = cursor + count
    else:
        # Small/test universes may not have enough distinct core and long-tail
        # symbols for a weighted batch. Retain ordinary round-robin in that case.
        start = cursor % len(ordered_symbols)
        batch = [
            ordered_symbols[(start + offset) % len(ordered_symbols)]
            for offset in range(count)
        ]
        next_cursor = (start + count) % len(ordered_symbols)

    results: list[Analysis] = []
    for symbol in batch:
        try:
            results.append(await analyze_fx(client, symbol, settings.min_signal_score))
        except Exception:
            log.exception("Autonomous FX scan failed for %s", symbol)
    return results, next_cursor, symbols
