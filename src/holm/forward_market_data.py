from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from math import isfinite
from typing import Any

import httpx

FUTURES_KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
FUTURES_TICKER_URL = "https://fapi.binance.com/fapi/v1/ticker/price"
FUTURES_AGGTRADES_URL = "https://fapi.binance.com/fapi/v1/aggTrades"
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
                "endTime": cutoff_ms,
                # Binance may return the currently-open candle as the single
                # row when limit=1. Over-fetch one row so closed-candle
                # filtering can still return the most recent completed candle.
                "limit": min(limit + 1, MAX_LIMIT),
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
    ordered = [rows[key] for key in sorted(rows)]
    # Preserve the public API's requested result count after over-fetching.
    return ordered[-limit:]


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

class AggTradeBudget:
    """Thread-safe per-cycle and per-minute public aggregate-trade request budget."""

    def __init__(
        self,
        *,
        max_weight: int = 16000,
        weight_per_minute: int = 1200,
    ) -> None:
        if max_weight < 0 or weight_per_minute <= 0:
            raise ValueError("aggregate-trade budget limits must be positive")
        self._remaining_weight = max_weight
        self._weight_per_minute = weight_per_minute
        self._next_request_at = 0.0
        self._lock = threading.Lock()

    @property
    def remaining_weight(self) -> int:
        with self._lock:
            return self._remaining_weight

    def consume(self, weight: int = 20) -> bool:
        if weight <= 0:
            raise ValueError("request weight must be positive")
        with self._lock:
            if self._remaining_weight < weight:
                return False
            self._remaining_weight -= weight
            now = time.monotonic()
            delay = max(0.0, self._next_request_at - now)
            self._next_request_at = max(now, self._next_request_at) + (
                weight * 60.0 / self._weight_per_minute
            )
        if delay:
            time.sleep(delay)
        return True


def fetch_aggregate_trades(
    symbol: str,
    start_ms: int,
    end_ms: int,
    *,
    client: httpx.Client | None = None,
    budget: AggTradeBudget | None = None,
    limit: int = 1000,
    max_pages: int = 3,
) -> list[dict[str, Any]] | None:
    """Fetch a complete public USD-M aggregate-trade window or return None.

    None means the page budget was exhausted or completeness could not be proven.
    """
    normalized_symbol = symbol.upper()
    if not normalized_symbol.endswith("USDT") or not normalized_symbol[:-4].isalnum():
        raise ValueError("only USD-M USDT symbols are supported")
    if start_ms < 0 or end_ms < start_ms or end_ms - start_ms >= 3_600_000:
        raise ValueError("aggregate-trade window must be non-negative and shorter than one hour")
    if not 1 <= limit <= 1000 or not 1 <= max_pages <= 100:
        raise ValueError("invalid aggregate-trade pagination limits")

    own_client = client is None
    http = client or httpx.Client(timeout=20.0)
    trades: dict[int, dict[str, Any]] = {}
    from_id: int | None = None
    complete = False
    try:
        for _ in range(max_pages):
            if budget is not None and not budget.consume(20):
                return None
            params: dict[str, Any] = {
                "symbol": normalized_symbol,
                "limit": limit,
            }
            if from_id is None:
                params.update({"startTime": start_ms, "endTime": end_ms})
            else:
                params["fromId"] = from_id
            response = http.get(FUTURES_AGGTRADES_URL, params=params)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, list):
                return None
            if not payload:
                complete = True
                break

            last_id: int | None = None
            last_timestamp: int | None = None
            for raw in payload:
                if not isinstance(raw, dict):
                    return None
                try:
                    trade_id = int(raw["a"])
                    price = float(raw["p"])
                    quantity = float(raw["q"])
                    timestamp = int(raw["T"])
                    buyer_is_maker = raw["m"]
                except (KeyError, TypeError, ValueError, OverflowError):
                    return None
                if (
                    trade_id < 0
                    or timestamp < 0
                    or not isfinite(price)
                    or price <= 0
                    or not isfinite(quantity)
                    or quantity <= 0
                    or not isinstance(buyer_is_maker, bool)
                ):
                    return None
                last_id = trade_id
                last_timestamp = timestamp
                if start_ms <= timestamp <= end_ms:
                    trades[trade_id] = {
                        "a": trade_id,
                        "p": str(raw["p"]),
                        "q": str(raw["q"]),
                        "T": timestamp,
                        "m": buyer_is_maker,
                    }
            if len(payload) < limit or (
                last_timestamp is not None and last_timestamp >= end_ms
            ):
                complete = True
                break
            if last_id is None or (from_id is not None and last_id < from_id):
                return None
            from_id = last_id + 1
        if not complete:
            return None
        return sorted(
            trades.values(), key=lambda trade: (trade["T"], trade["a"])
        )
    finally:
        if own_client:
            http.close()
