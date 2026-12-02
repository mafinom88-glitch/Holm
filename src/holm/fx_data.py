from __future__ import annotations

import asyncio
import time
from math import isfinite
from datetime import UTC, datetime

import httpx

from holm.fx import is_fx_symbol, normalize_fx_symbol


class FXMarketDataError(RuntimeError):
    pass


class TwelveDataClient:
    """Read-only FX/XAU candle client with a conservative shared request budget."""

    REQUEST_INTERVAL_SECONDS = 8.2
    CACHE_TTL_SECONDS = 60.0
    RATE_LIMIT_COOLDOWN_SECONDS = 60.0
    DAILY_CREDIT_BUDGET = 700

    def __init__(self, api_key: str, timeout: float = 12.0) -> None:
        if not api_key.strip():
            raise ValueError("Twelve Data API key is required")
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._base_url = "https://api.twelvedata.com"
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._cooldown_until = 0.0
        self._cache: dict[tuple[str, str, int], tuple[float, list[dict]]] = {}
        self._price_cache: dict[str, tuple[float, float]] = {}
        self._forex_symbols_cache: tuple[float, list[str]] | None = None
        self._daily_request_date = datetime.now(UTC).date()
        self._daily_request_count = 0

    def _reserve_daily_credit(self) -> None:
        today = datetime.now(UTC).date()
        if today != self._daily_request_date:
            self._daily_request_date = today
            self._daily_request_count = 0
        if self._daily_request_count >= self.DAILY_CREDIT_BUDGET:
            raise FXMarketDataError(
                "Holm reached its conservative daily FX API credit budget; "
                "scanning resumes after the UTC daily reset"
            )
        self._daily_request_count += 1

    @staticmethod
    def provider_symbol(symbol: str) -> str:
        normalized = normalize_fx_symbol(symbol)
        return f"{normalized[:3]}/{normalized[3:]}"

    async def available_forex_symbols(self, force_refresh: bool = False) -> list[str]:
        """Return the provider's supported physical FX pairs, refreshed daily."""
        now = time.monotonic()
        if (
            not force_refresh and self._forex_symbols_cache
            and now - self._forex_symbols_cache[0] < 86400
        ):
            return list(self._forex_symbols_cache[1])

        async with self._request_lock:
            now = time.monotonic()
            if (
                not force_refresh and self._forex_symbols_cache
                and now - self._forex_symbols_cache[0] < 86400
            ):
                return list(self._forex_symbols_cache[1])
            if now < self._cooldown_until:
                raise FXMarketDataError("Twelve Data rate-limit cooldown is active")
            delay = self._next_request_at - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + self.REQUEST_INTERVAL_SECONDS
            self._reserve_daily_credit()
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.get(
                        f"{self._base_url}/forex_pairs",
                        headers={"Authorization": f"apikey {self._api_key}"},
                    )
                    response.raise_for_status()
                    payload = response.json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 429:
                    self._cooldown_until = (
                        time.monotonic() + self.RATE_LIMIT_COOLDOWN_SECONDS
                    )
                    self._next_request_at = self._cooldown_until
                raise FXMarketDataError(
                    f"Twelve Data forex catalog returned HTTP {exc.response.status_code}"
                ) from None
            except (httpx.HTTPError, ValueError) as exc:
                raise FXMarketDataError("Twelve Data forex catalog request failed") from exc

            if isinstance(payload, dict) and payload.get("status") == "error":
                raise FXMarketDataError(
                    "Twelve Data forex catalog error: "
                    f"{str(payload.get('message', 'unknown'))[:160]}"
                )
            entries = payload if isinstance(payload, list) else (
                payload.get("data", payload.get("values", []))
                if isinstance(payload, dict) else []
            )
            if not isinstance(entries, list):
                raise FXMarketDataError("Twelve Data returned an invalid forex catalog")
            symbols = {
                normalize_fx_symbol(str(item.get("symbol", "")))
                for item in entries
                if isinstance(item, dict) and is_fx_symbol(str(item.get("symbol", "")))
            }
            # Gold is included explicitly; it is a metal quote, not a crypto token.
            symbols.add("XAUUSD")
            if not symbols:
                raise FXMarketDataError("Twelve Data forex catalog contained no supported pairs")
            result = sorted(symbols)
            self._forex_symbols_cache = (time.monotonic(), result)
            return list(result)

    async def time_series(
        self, symbol: str, interval: str, outputsize: int = 200
    ) -> list[dict]:
        provider_symbol = self.provider_symbol(symbol)
        bounded_outputsize = min(max(outputsize, 1), 5000)
        cache_key = (provider_symbol, interval, bounded_outputsize)
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached and now - cached[0] < self.CACHE_TTL_SECONDS:
            return [dict(candle) for candle in cached[1]]

        params = {
            "symbol": provider_symbol,
            "interval": interval,
            "outputsize": bounded_outputsize,
            "timezone": "UTC",
            "order": "asc",
        }
        async with self._request_lock:
            # Recheck after acquiring the lock so concurrent identical calls share one request.
            now = time.monotonic()
            cached = self._cache.get(cache_key)
            if cached and now - cached[0] < self.CACHE_TTL_SECONDS:
                return [dict(candle) for candle in cached[1]]
            if now < self._cooldown_until:
                raise FXMarketDataError("Twelve Data rate-limit cooldown is active")

            delay = self._next_request_at - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + self.REQUEST_INTERVAL_SECONDS
            self._reserve_daily_credit()

            try:
                candles = await self._fetch_time_series(params)
            except FXMarketDataError as exc:
                if "HTTP 429" in str(exc):
                    self._cooldown_until = (
                        time.monotonic() + self.RATE_LIMIT_COOLDOWN_SECONDS
                    )
                    self._next_request_at = self._cooldown_until
                raise

            self._cache[cache_key] = (time.monotonic(), candles)
            return [dict(candle) for candle in candles]

    async def price(self, symbol: str) -> float:
        """Fetch a fresh provider quote for entry-readiness checks."""
        provider_symbol = self.provider_symbol(symbol)
        now = time.monotonic()
        cached = self._price_cache.get(provider_symbol)
        if cached and now - cached[0] < 5.0:
            return cached[1]

        async with self._request_lock:
            now = time.monotonic()
            cached = self._price_cache.get(provider_symbol)
            if cached and now - cached[0] < 5.0:
                return cached[1]
            if now < self._cooldown_until:
                raise FXMarketDataError("Twelve Data rate-limit cooldown is active")
            delay = self._next_request_at - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + self.REQUEST_INTERVAL_SECONDS
            self._reserve_daily_credit()
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.get(
                        f"{self._base_url}/price",
                        params={"symbol": provider_symbol},
                        headers={"Authorization": f"apikey {self._api_key}"},
                    )
                    response.raise_for_status()
                    payload = response.json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 429:
                    self._cooldown_until = (
                        time.monotonic() + self.RATE_LIMIT_COOLDOWN_SECONDS
                    )
                    self._next_request_at = self._cooldown_until
                raise FXMarketDataError(
                    f"Twelve Data price returned HTTP {exc.response.status_code}"
                ) from None
            except (httpx.HTTPError, ValueError) as exc:
                raise FXMarketDataError("Twelve Data price request or JSON parsing failed") from exc
            try:
                value = float(payload["price"])
            except (KeyError, TypeError, ValueError):
                raise FXMarketDataError("Twelve Data returned an invalid live price") from None
            if not isfinite(value) or value <= 0:
                raise FXMarketDataError("Twelve Data returned a non-positive live price")
            self._price_cache[provider_symbol] = (time.monotonic(), value)
            return value


    async def _fetch_time_series(self, params: dict) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._base_url}/time_series",
                    params=params,
                    headers={"Authorization": f"apikey {self._api_key}"},
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise FXMarketDataError(
                f"Twelve Data returned HTTP {exc.response.status_code}"
            ) from None
        except (httpx.HTTPError, ValueError) as exc:
            raise FXMarketDataError("Twelve Data request or JSON parsing failed") from exc
        if not isinstance(payload, dict):
            raise FXMarketDataError("Twelve Data returned a non-object response")
        if payload.get("status") == "error" or not isinstance(payload.get("values"), list):
            message = str(payload.get("message", "No time-series values returned"))
            raise FXMarketDataError(f"Twelve Data response error: {message[:180]}")
        return self.normalize_values(payload["values"])

    @staticmethod
    def normalize_values(values: list[dict]) -> list[dict[str, float | int]]:
        candles = []
        for item in values:
            try:
                stamp = datetime.fromisoformat(item["datetime"])
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=UTC)
                candles.append({
                    "timestamp": int(stamp.timestamp() * 1000),
                    "open": float(item["open"]),
                    "high": float(item["high"]),
                    "low": float(item["low"]),
                    "close": float(item["close"]),
                    # FX providers commonly do not expose consolidated traded volume.
                    "volume": float(item.get("volume") or 0),
                })
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        candles.sort(key=lambda candle: candle["timestamp"])
        return candles
