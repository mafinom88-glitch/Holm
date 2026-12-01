from __future__ import annotations

from typing import Any

import httpx


class MarketDataError(RuntimeError):
    pass


class BinancePublicClient:
    """Unauthenticated Binance public endpoints; deliberately has no API-key support."""

    def __init__(
        self,
        spot_base_url: str = "https://api.binance.com",
        futures_base_url: str = "https://fapi.binance.com",
        timeout: float = 10.0,
    ) -> None:
        self._spot = spot_base_url.rstrip("/")
        self._futures = futures_base_url.rstrip("/")
        self._timeout = timeout

    async def _get(self, base: str, path: str, params: dict[str, Any]) -> Any:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(f"{base}{path}", params=params)
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise MarketDataError(f"Public market-data request failed: {exc}") from exc

    async def spot_klines(self, symbol: str, interval: str = "1h", limit: int = 200) -> list:
        return await self._get(self._spot, "/api/v3/klines",
                               {"symbol": symbol.upper(), "interval": interval,
                                "limit": min(max(limit, 1), 1000)})

    async def futures_klines(self, symbol: str, interval: str = "1h", limit: int = 200) -> list:
        return await self._get(self._futures, "/fapi/v1/klines",
                               {"symbol": symbol.upper(), "interval": interval,
                                "limit": min(max(limit, 1), 1500)})

    async def spot_ticker(self, symbol: str) -> dict:
        return await self._get(self._spot, "/api/v3/ticker/price", {"symbol": symbol.upper()})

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
