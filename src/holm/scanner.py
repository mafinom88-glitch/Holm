from __future__ import annotations

import logging
from datetime import UTC, datetime

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.market_data import BinancePublicClient

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")


async def analyze_crypto(
    client: BinancePublicClient, symbol: str, min_score: int = 75,
    settings: Settings | None = None, futures: bool = False
) -> Analysis:
    rows = await (client.futures_klines(symbol, "1h", 200) if futures
                  else client.spot_klines(symbol, "1h", 200))
    candles = client.normalize_klines(rows)
    if len(candles) < 30:
        return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                        cautions=["Exchange returned too few candles"])
    candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
    age = (datetime.now(UTC) - candle_time).total_seconds()
    if age > 7200:
        return Analysis(symbol, "NEUTRAL", 0, "STALE_DATA",
                        cautions=[f"Latest hourly candle is stale ({int(age)} seconds old)"])
    result = analyze_candles(symbol, candles, min_score)
    if futures:
        result.symbol = f"{symbol} Futures"
    else:
        result.symbol = f"{symbol} Spot"
    return result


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
