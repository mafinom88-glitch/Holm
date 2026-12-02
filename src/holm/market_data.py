from __future__ import annotations

# isort: skip_file

import asyncio
import html.parser
import logging
import time
import typing
import urllib.parse

import httpx


log = logging.getLogger(__name__)


class MarketDataError(RuntimeError):
    pass


class _AnnouncementLinks(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str]] = []
        self._href = ""
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._href:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            title = " ".join(" ".join(self._parts).split())
            if title and "/support/announcement/" in self._href:
                self.links.append({
                    "title": title,
                    "url": urllib.parse.urljoin("https://www.binance.com", self._href),
                })
            self._href = ""
            self._parts = []


class BinancePublicClient:
    """Unauthenticated Binance public endpoints; deliberately has no API-key support."""

    UNIVERSE_CACHE_SECONDS = 300
    FIAT_ASSETS = frozenset({
        "USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "CNY", "CNH",
        "HKD", "SGD", "NOK", "SEK", "DKK", "PLN", "CZK", "HUF", "TRY", "ZAR",
        "MXN", "BRL", "INR", "KRW", "THB", "AED", "SAR", "ILS", "TWD",
    })
    # Exclude well-known tokenized equity/index tickers; Holm is not an equities scanner.
    NON_CRYPTO_BASE_ASSETS = frozenset({
        "AAPL", "AMZN", "AVGO", "BABA", "COIN", "CRCL", "GOOGL", "HOOD",
        "INTC", "META", "MSFT", "MSTR", "NFLX", "NVDA", "ORCL", "PLTR",
        "QQQ", "SPY", "TSLA",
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
        self._listing_cache: tuple[float, list[dict[str, str]]] | None = None

    async def _get(self, base: str, path: str, params: dict[str, typing.Any]) -> typing.Any:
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

    async def futures_ticker(self, symbol: str) -> dict:
        return await self._get(
            self._futures, "/fapi/v1/ticker/price", {"symbol": symbol.upper()}
        )

    async def tradable_universe(self, force_refresh: bool = False) -> list[tuple[str, str]]:
        """Return active crypto spot pairs and USD-M perpetuals, excluding fiat-only pairs."""
        now = time.monotonic()
        if (
            not force_refresh and self._universe_cache
            and now - self._universe_cache[0] < self.UNIVERSE_CACHE_SECONDS
        ):
            return list(self._universe_cache[1])

        spot_info, futures_info = await asyncio.gather(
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
                    and item.get("baseAsset") != item.get("quoteAsset")
                    and item.get("baseAsset") not in self.NON_CRYPTO_BASE_ASSETS
                    and not (
                        item.get("baseAsset") in self.FIAT_ASSETS
                        and item.get("quoteAsset") in self.FIAT_ASSETS
                    )
                ):
                    universe.append(("spot", str(item["symbol"]).upper()))
        else:
            log.warning("Unable to refresh Binance Spot universe: %s", spot_info)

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
            log.warning("Unable to refresh Binance USD-M universe: %s", futures_info)

        if not universe:
            raise MarketDataError("Unable to refresh either Binance Spot or USD-M universe")

        # Stable ordering makes round-robin batches deterministic across restarts.
        universe = sorted(set(universe), key=lambda item: (item[0], item[1]))
        if not universe:
            raise MarketDataError("Binance returned no eligible active crypto markets")
        self._universe_cache = (time.monotonic(), universe)
        return list(universe)

    async def upcoming_crypto_listings(
        self, force_refresh: bool = False
    ) -> list[dict[str, str]]:
        """Read upcoming crypto listing notices from Binance's official listing category."""
        now = time.monotonic()
        if (
            not force_refresh and self._listing_cache
            and now - self._listing_cache[0] < 600
        ):
            return [dict(item) for item in self._listing_cache[1]]
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    "https://www.binance.com/en/support/announcement/list/48"
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise MarketDataError("Unable to read Binance official listing notices") from exc

        parser = _AnnouncementLinks()
        parser.feed(response.text)
        upcoming = []
        for item in parser.links:
            title = item["title"]
            normalized = title.casefold()
            if not any(term in normalized for term in (
                "will list", "will launch", "will add new trading pairs",
                "new cryptocurrency listing",
            )):
                continue
            if any(term in normalized for term in (
                "bstocks", "stock", "tradfi", "collateral", "options",
            )):
                continue
            upcoming.append(item)
        unique = {item["url"]: item for item in upcoming}
        result = list(unique.values())[:30]
        self._listing_cache = (time.monotonic(), result)
        return [dict(item) for item in result]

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
