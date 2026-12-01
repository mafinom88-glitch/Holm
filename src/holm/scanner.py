from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from statistics import mean

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.fx_data import TwelveDataClient
from holm.market_data import BinancePublicClient
from holm.plans import build_trade_plan

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
DEFAULT_FX_WATCHLIST = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD")
# Binance and Twelve Data use different interval identifiers for 15-minute and daily candles.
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


def _combine_timeframes(
    symbol: str, market: str, analyses: dict[str, Analysis],
    candles_by_tf: dict[str, list[dict]], min_score: int
) -> Analysis:
    primary = analyses["1h"]
    timeframe_order = ("1d", "4h", "1h", "15m")
    directions = [analyses[tf].direction for tf in timeframe_order]
    aligned = primary.direction != "NEUTRAL" and all(
        direction == primary.direction for direction in directions
    )
    average_score = mean(result.score for result in analyses.values())
    score = min(100, int(average_score + (10 if aligned else 0)))
    evidence = []
    for timeframe in timeframe_order:
        evidence.extend(f"{timeframe}: {item}" for item in analyses[timeframe].evidence[:3])
    cautions = []
    if aligned:
        evidence.insert(0, "15m, 1h, 4h and 1d timeframes align on " + primary.direction)
    else:
        cautions.append("Daily and intraday timeframes are not fully aligned; no signal")
    for timeframe in timeframe_order:
        if analyses[timeframe].direction != primary.direction:
            cautions.append(f"{timeframe} direction conflicts with the 1h view")
    plan = (
        build_trade_plan(primary.direction, candles_by_tf["1h"])
        if aligned and score >= min_score else None
    )
    status = "ALERT_CANDIDATE" if plan is not None else "NO_SIGNAL"
    if not aligned or score < min_score:
        cautions.append("Multi-timeframe quality threshold not met")
    elif plan is None:
        cautions.append("No valid unfilled FVG retest plan with structural risk and at least 1.5R")
    cautions.append("Probabilistic analysis, not a guarantee or execution instruction")
    quality = "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW"
    display_symbol = "XAU/USD" if symbol == "XAUUSD" else symbol
    return Analysis(
        f"{display_symbol} {market}", primary.direction, score, quality,
        evidence, cautions, status, candles_by_tf["1h"].copy(), plan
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

    try:
        rows_by_tf = await asyncio.gather(*(fetch(interval) for _, interval, _ in TIMEFRAMES))
    except Exception as exc:
        raise RuntimeError(f"Unable to retrieve all required timeframes for {symbol}") from exc
    analyses: dict[str, Analysis] = {}
    candles_by_tf: dict[str, list[dict]] = {}
    for (timeframe, _, seconds), rows in zip(TIMEFRAMES, rows_by_tf, strict=True):
        candles = client.normalize_klines(rows)
        if len(candles) < 30:
            return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                            cautions=[f"Not enough {timeframe} candles"])
        candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
        age = (datetime.now(UTC) - candle_time).total_seconds()
        if age < -60:
            return Analysis(symbol, "NEUTRAL", 0, "FUTURE_DATA",
                            cautions=[f"Latest {timeframe} candle has a future timestamp"])
        if age > seconds * 2:
            return Analysis(symbol, "NEUTRAL", 0, "STALE_DATA",
                            cautions=[
                                f"Latest {timeframe} candle is stale ({int(age)} seconds old)"
                            ])
        candles_by_tf[timeframe] = candles
        analyses[timeframe] = analyze_candles(symbol, candles, min_score)
    market = "Futures" if futures else "Spot"
    return _combine_timeframes(symbol, market, analyses, candles_by_tf, min_score)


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
    rows_by_tf = await asyncio.gather(*(
        client.time_series(symbol, provider_interval, 200)
        for _, provider_interval, _ in FX_TIMEFRAMES
    ))
    analyses: dict[str, Analysis] = {}
    candles_by_tf: dict[str, list[dict]] = {}
    for (timeframe, _, seconds), candles in zip(FX_TIMEFRAMES, rows_by_tf, strict=True):
        if timeframe == "1d":
            candles = _exclude_future_daily_candles(candles)
            if not candles:
                return Analysis(
                    symbol, "NEUTRAL", 0, "FUTURE_DATA",
                    cautions=[
                        "No valid completed daily FX candle; future data excluded"
                    ],
                )
        if len(candles) < 30:
            return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                            cautions=[f"Not enough {timeframe} FX candles"])
        candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
        age = (datetime.now(UTC) - candle_time).total_seconds()
        if age < -60:
            return Analysis(symbol, "NEUTRAL", 0, "FUTURE_DATA",
                            cautions=[f"Latest {timeframe} FX candle has a future timestamp"])
        if age > seconds * 2:
            return Analysis(symbol, "NEUTRAL", 0, "STALE_DATA",
                            cautions=[
                                f"Latest {timeframe} FX candle is stale ({int(age)} seconds old)"
                            ])
        candles_by_tf[timeframe] = candles
        analyses[timeframe] = analyze_candles(
            symbol, candles, min_score, volume_is_real=False
        )
    return _combine_timeframes(symbol, "FX data feed", analyses, candles_by_tf, min_score)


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
