from __future__ import annotations

import logging
from datetime import UTC, datetime

from holm.analysis import Analysis, analyze_candles
from holm.config import Settings
from holm.market_data import BinancePublicClient

log = logging.getLogger(__name__)
DEFAULT_CRYPTO_WATCHLIST = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")


async def analyze_crypto(
    client: BinancePublicClient, symbol: str, min_score: int = 75, futures: bool = False
) -> Analysis:
    rows = await (client.futures_klines(symbol, "1h", 200) if futures
                  else client.spot_klines(symbol, "1h", 200))
    candles = client.normalize_klines(rows)
    if len(candles) < 30:
        return Analysis(symbol, "NEUTRAL", 0, "INSUFFICIENT_DATA",
                        cautions=["Exchange returned too few candles"])
    # Binance kline timestamps are milliseconds. Reject stale last completed candle data.
    candle_time = datetime.fromtimestamp(int(candles[-1]["timestamp"]) / 1000, UTC)
    age = (datetime.now(UTC) - candle_time).total_seconds()
    if age > Settings().max_market_data_age_seconds * 10:
        return Analysis(symbol, "NEUTRAL", 0, "STALE_DATA",
                        cautions=[f"Latest candle is stale ({int(age)} seconds old)"])
    return analyze_candles(symbol, candles, min_score)


async def scan_watchlist(
    client: BinancePublicClient, settings: Settings
) -> list[Analysis]:
    results: list[Analysis] = []
    for symbol in DEFAULT_CRYPTO_WATCHLIST:
        try:
            result = await analyze_crypto(client, symbol, settings.min_signal_score)
            results.append(result)
        except Exception:
            log.exception("Market scan failed for %s", symbol)
    return results
