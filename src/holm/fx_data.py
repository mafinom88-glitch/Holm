from __future__ import annotations

from datetime import UTC, datetime

import httpx

from holm.fx import normalize_fx_symbol


class FXMarketDataError(RuntimeError):
    pass


class TwelveDataClient:
    """Read-only FX/XAU candle client. API key is sent in an HTTP header, never logged."""

    def __init__(self, api_key: str, timeout: float = 12.0) -> None:
        if not api_key.strip():
            raise ValueError("Twelve Data API key is required")
        self._api_key = api_key.strip()
        self._timeout = timeout
        self._base_url = "https://api.twelvedata.com"

    @staticmethod
    def provider_symbol(symbol: str) -> str:
        normalized = normalize_fx_symbol(symbol)
        return f"{normalized[:3]}/{normalized[3:]}"

    async def time_series(
        self, symbol: str, interval: str, outputsize: int = 200
    ) -> list[dict]:
        provider_symbol = self.provider_symbol(symbol)
        params = {
            "symbol": provider_symbol,
            "interval": interval,
            "outputsize": min(max(outputsize, 1), 5000),
            "timezone": "UTC",
            "order": "asc",
        }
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
