from __future__ import annotations

import time
from typing import Any

import httpx


class MarketDataError(RuntimeError):
    pass


class BinancePublicClient:
    """Unauthenticated Binance public endpoints; deliberately has no API-key support."""

    UNIVERSE_CACHE_SECONDS = 300
    SPOT_QUOTE_ASSETS = frozenset({
        "USDT", "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BTC", "ETH", "BNB",
    })
    FUTURES_QUOTE_ASSETS = frozenset({"USDT", "USDC"})

    def __init__(
        self,
        spot_base_url: str = "https://api.binance.com",
        futures_base_url: str = "https://fapi.binance.com",
        timeout: float = 10.0,
    ) -> None:
        self._spot = spot_base_url.rstrip("/")
        self._futures = futures_base_url.rstrip("/")
        self._timeout = timeout
        self._universe_cache: tuple[float, list[tuple[str, str]]] | None = None

    async def _get(self, base: str, path: str, params: dict[str, Any]) -> Any:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(f"{base}{path}", params=params)
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise MarketDataError(f"Public market-data request failed: {exc}") from exc

    async def spot_klines(self, symbol: str, interval: str = "1h", limit: int = 200) -> list:
        return await self._get(
            self._spot, "/api/v3/klines",
            {"symbol": symbol.upper(), "interval": interval, "limit": min(max(limit, 1), 1000)},
        )

    async def futures_klines(self, symbol: str, interval: str = "1h", limit: int = 200) -> list:
        return await self._get(
            self._futures, "/fapi/v1/klines",
            {"symbol": symbol.upper(), "interval": interval, "limit": min(max(limit, 1), 1500)},
        )

    async def spot_ticker(self, symbol: str) -> dict:
        return await self._get(self._spot, "/api/v3/ticker/price", {"symbol": symbol.upper()})

    async def tradable_universe(self, force_refresh: bool = False) -> list[tuple[str, str]]:
        """Return all active spot pairs and USD-M perpetuals in supported crypto quotes."""
        now = time.monotonic()
        if (
            not force_refresh and self._universe_cache
            and now - self._universe_cache[0] < self.UNIVERSE_CACHE_SECONDS
        ):
            return list(self._universe_cache[1])

        spot_info, futures_info = await __import__("asyncio").gather(
            self._get(self._spot, "/api/v3/exchangeInfo", {}),
            self._get(self._futures, "/fapi/v1/exchangeInfo", {}),
            return_exceptions=True,
        )
        universe: list[tuple[str, str]] = []
        if not isinstance(spot_info, Exception):
            for item in spot_info.get("symbols", []):
                if (
                    item.get("status") == "TRADING"
                    and item.get("isSpotTradingAllowed", False)
                    and item.get("quoteAsset") in self.SPOT_QUOTE_ASSETS
                    and item.get("baseAsset") != item.get("quoteAsset")
                ):
                    universe.append(("spot", str(item["symbol"]).upper()))
        else:
            raise MarketDataError(f"Unable to refresh Binance Spot universe: {spot_info}")

        if not isinstance(futures_info, Exception):
            for item in futures_info.get("symbols", []):
                if (
                    item.get("status") == "TRADING"
                    and item.get("contractType") == "PERPETUAL"
                    and item.get("quoteAsset") in self.FUTURES_QUOTE_ASSETS
                    and item.get("baseAsset") != item.get("quoteAsset")
                ):
                    universe.append(("futures", str(item["symbol"]).upper()))
        else:
            raise MarketDataError(f"Unable to refresh Binance USD-M universe: {futures_info}")

        # Stable ordering makes round-robin batches deterministic across restarts.
        universe = sorted(set(universe), key=lambda item: (item[0], item[1]))
        if not universe:
            raise MarketDataError("Binance returned no eligible active crypto markets")
        self._universe_cache = (time.monotonic(), universe)
        return list(universe)

    @staticmethod
    def normalize_klines(rows: list) -> list[dict[str, float | int]]:
        normalized = []
        for row in rows:
            if len(row) < 6:
                continue
            normalized.append({
                "timestamp": int(row[0]), "open": float(row[1]), "high": float(row[2]),
                "low": float(row[3]), "close": float(row[4]), "volume": float(row[5]),
            })
        return normalized
