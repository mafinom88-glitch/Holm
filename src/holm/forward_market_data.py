from __future__ import annotations

from datetime import UTC, datetime
from math import isfinite
from typing import Any

import httpx

FUTURES_KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
FUTURES_TICKER_URL = "https://fapi.binance.com/fapi/v1/ticker/price"
INTERVALS = {"15m", "1h", "4h", "1d"}
MAX_LIMIT = 1500


def fetch_closed_klines(
    symbol: str,
    interval: str,
    *,
    cutoff_ms: int,
    start_ms: int | None = None,
    limit: int = 500,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Fetch public USD-M Futures klines, excluding candles not closed by cutoff."""
    normalized_symbol = symbol.upper()
    if not normalized_symbol.endswith("USDT") or not normalized_symbol[:-4].isalnum():
        raise ValueError("only USD-M USDT symbols are supported")
    if interval not in INTERVALS:
        raise ValueError("unsupported USD-M kline interval")
    if cutoff_ms < 0 or (start_ms is not None and start_ms < 0):
        raise ValueError("timestamps must be non-negative")
    if start_ms is not None and start_ms > cutoff_ms:
        raise ValueError("start_ms must not be after cutoff_ms")
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")

    own_client = client is None
    http = client or httpx.Client(timeout=20.0)
    try:
        response = http.get(
            FUTURES_KLINES_URL,
            params={
                "symbol": normalized_symbol, "interval": interval,
                "endTime": cutoff_ms, "limit": limit,
                **({"startTime": start_ms} if start_ms is not None else {}),
            },
        )
        response.raise_for_status()
        payload = response.json()
    finally:
        if own_client:
            http.close()

    if not isinstance(payload, list):
        raise ValueError("Binance kline response must be a list")
    rows: dict[int, dict[str, Any]] = {}
    for raw in payload:
        if not isinstance(raw, list) or len(raw) < 7:
            raise ValueError("malformed Binance kline row")
        try:
            timestamp = int(raw[0])
            values = {
                "open": float(raw[1]), "high": float(raw[2]),
                "low": float(raw[3]), "close": float(raw[4]),
                "volume": float(raw[5]), "close_time": int(raw[6]),
                "quote_volume": float(raw[7]) if len(raw) > 7 else 0.0,
            }
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("non-numeric Binance kline field") from exc
        if timestamp < 0 or values["close_time"] < timestamp:
            raise ValueError("invalid Binance kline timestamps")
        if values["close_time"] > cutoff_ms:
            continue
        prices = (values["open"], values["high"], values["low"], values["close"])
        if (
            not all(isfinite(value) and value > 0 for value in prices)
            or not isfinite(values["volume"]) or values["volume"] < 0
            or not isfinite(values["quote_volume"]) or values["quote_volume"] < 0
            or values["high"] < max(values["open"], values["close"])
            or values["low"] > min(values["open"], values["close"])
        ):
            raise ValueError("invalid Binance kline OHLCV values")
        if start_ms is not None and timestamp < start_ms:
            continue
        rows[timestamp] = {"timestamp": timestamp, **values}
    return [rows[key] for key in sorted(rows)]


def fetch_futures_price(
    symbol: str, *, client: httpx.Client | None = None
) -> float:
    """Read the public USD-M Futures last price; no account credentials."""
    normalized_symbol = symbol.upper()
    if not normalized_symbol.endswith("USDT") or not normalized_symbol[:-4].isalnum():
        raise ValueError("only USD-M USDT symbols are supported")
    own_client = client is None
    http = client or httpx.Client(timeout=10.0)
    try:
        response = http.get(FUTURES_TICKER_URL, params={"symbol": normalized_symbol})
        response.raise_for_status()
        payload = response.json()
    finally:
        if own_client:
            http.close()
    if not isinstance(payload, dict) or payload.get("symbol") != normalized_symbol:
        raise ValueError("unexpected Binance ticker response")
    try:
        price = float(payload["price"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid Binance ticker price") from exc
    if not isfinite(price) or price <= 0:
        raise ValueError("invalid Binance ticker price")
    return price


def capture_cutoff_ms(now: datetime | None = None) -> int:
    """Capture an explicit timezone-aware UTC cutoff for one polling cycle."""
    captured = now or datetime.now(UTC)
    if captured.tzinfo is None:
        raise ValueError("cutoff time must be timezone-aware")
    return int(captured.astimezone(UTC).timestamp() * 1000)

def fetch_next_bar_open(
    symbol: str,
    interval: str,
    *,
    signal_close_ms: int,
    cutoff_ms: int,
    client: httpx.Client | None = None,
) -> float | None:
    """Read the first observable next-bar open after a closed signal candle."""
    normalized_symbol = symbol.upper()
    if not normalized_symbol.endswith("USDT") or not normalized_symbol[:-4].isalnum():
        raise ValueError("only USD-M USDT symbols are supported")
    if interval not in INTERVALS:
        raise ValueError("unsupported USD-M kline interval")
    if signal_close_ms < 0 or cutoff_ms < 0:
        raise ValueError("timestamps must be non-negative")
    expected_open_ms = signal_close_ms + 1
    if cutoff_ms < expected_open_ms:
        return None

    own_client = client is None
    http = client or httpx.Client(timeout=20.0)
    try:
        response = http.get(
            FUTURES_KLINES_URL,
            params={
                "symbol": normalized_symbol,
                "interval": interval,
                "startTime": expected_open_ms,
                "endTime": cutoff_ms,
                "limit": 1,
            },
        )
        response.raise_for_status()
        payload = response.json()
    finally:
        if own_client:
            http.close()

    if not isinstance(payload, list):
        raise ValueError("Binance next-bar response must be a list")
    if not payload:
        return None
    raw = payload[0]
    if not isinstance(raw, list) or len(raw) < 7:
        raise ValueError("malformed Binance next-bar row")
    try:
        open_ms = int(raw[0])
        close_ms = int(raw[6])
        open_price = float(raw[1])
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid Binance next-bar fields") from exc
    if open_ms != expected_open_ms or close_ms < open_ms or open_ms > cutoff_ms:
        raise ValueError("next-bar data is missing or misaligned")
    if not isfinite(open_price) or open_price <= 0:
        raise ValueError("invalid Binance next-bar open price")
    return open_price
