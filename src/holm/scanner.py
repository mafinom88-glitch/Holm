from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from statistics import mean

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.market_data import BinancePublicClient

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
TIMEFRAMES = (("15m", 900), ("1h", 3600), ("4h", 14400))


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
        rows_by_tf = await asyncio.gather(*(fetch(interval) for interval, _ in TIMEFRAMES))
    except Exception as exc:
        raise RuntimeError(f"Unable to retrieve all required timeframes for {symbol}") from exc

    analyses: dict[str, Analysis] = {}
    candles_by_tf: dict[str, list[dict]] = {}
    for (interval, seconds), rows in zip(TIMEFRAMES, rows_by_tf, strict=True):
        candles = client.normalize_klines(rows)
        if len(candles) < 30:
            return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                            cautions=[f"Not enough {interval} candles"])
        candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
        age = (datetime.now(UTC) - candle_time).total_seconds()
        if age > seconds * 2:
            return Analysis(
                symbol, "NEUTRAL", 0, "STALE_DATA",
                cautions=[f"Latest {interval} candle is stale ({int(age)} seconds old)"],
            )
        candles_by_tf[interval] = candles
        analyses[interval] = analyze_candles(symbol, candles, min_score)

    primary = analyses["1h"]
    directions = [analyses[tf].direction for tf, _ in TIMEFRAMES]
    aligned = primary.direction != "NEUTRAL" and all(
        direction == primary.direction for direction in directions
    )
    average_score = mean(result.score for result in analyses.values())
    score = min(100, int(average_score + (10 if aligned else 0)))
    evidence = []
    for timeframe in ("4h", "1h", "15m"):
        result = analyses[timeframe]
        evidence.extend(f"{timeframe}: {item}" for item in result.evidence[:3])
    cautions = []
    if aligned:
        evidence.insert(0, f"15m, 1h and 4h timeframes align on {primary.direction}")
    else:
        cautions.append("Multi-timeframe directions are not fully aligned; no signal")
    for timeframe in ("4h", "1h", "15m"):
        if analyses[timeframe].direction != primary.direction:
            cautions.append(f"{timeframe} direction conflicts with the 1h view")
    status = "ALERT_CANDIDATE" if aligned and score >= min_score else "NO_SIGNAL"
    if status == "NO_SIGNAL":
        cautions.append("Multi-timeframe quality threshold not met")
    cautions.append("Probabilistic analysis, not a guarantee or execution instruction")
    quality = "HIGH" if score >= 85 else "MEDIUM" if score >= 75 else "LOW"
    market = "Futures" if futures else "Spot"
    return Analysis(
        f"{symbol} {market}", primary.direction, score, quality,
        evidence, cautions, status, candles_by_tf["1h"].copy()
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
