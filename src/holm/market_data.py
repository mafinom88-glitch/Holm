from __future__ import annotations

# isort: skip_file

import asyncio
import html.parser
import logging
import math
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
        futures_base_url: str = "https://fapi.binance.com",
        timeout: float = 10.0,
    ) -> None:
        self._futures = futures_base_url.rstrip("/")
        self._timeout = timeout
        self._universe_cache: tuple[float, list[tuple[str, str]]] | None = None
        self._listing_cache: tuple[float, list[dict[str, str]]] | None = None
        self._request_semaphore = asyncio.Semaphore(15)
        self._volatility_priority: list[str] = []
        self._quote_volume_by_symbol: dict[str, float] = {}
        self._cooldown_until = 0.0
        self._order_flow_weight_budget = 100
        self._order_flow_weight_used = 0

    async def _get(self, base: str, path: str, params: dict[str, typing.Any]) -> typing.Any:
        """Bound public API concurrency and retry transient/rate-limit failures safely."""
        for attempt in range(3):
            try:
                async with self._request_semaphore:
                    cooldown = self._cooldown_until - time.monotonic()
                    if cooldown > 0:
                        await asyncio.sleep(cooldown)
                    async with httpx.AsyncClient(timeout=self._timeout) as client:
                        response = await client.get(f"{base}{path}", params=params)
                        response.raise_for_status()
                        return response.json()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status in {418, 429}:
                    try:
                        retry_after = float(exc.response.headers.get("Retry-After", "0"))
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    delay = max(retry_after, min(2 ** attempt, 30))
                    self._cooldown_until = max(
                        self._cooldown_until, time.monotonic() + delay
                    )
                    if attempt < 2:
                        continue
                    raise MarketDataError(
                        f"Binance public API rate limit response HTTP {status}"
                    ) from None
                if 500 <= status < 600 and attempt < 2:
                    await asyncio.sleep(min(2 ** attempt, 8))
                    continue
                raise MarketDataError(
                    f"Binance public market-data endpoint returned HTTP {status}"
                ) from None
            except httpx.HTTPError as exc:
                if attempt < 2:
                    await asyncio.sleep(min(2 ** attempt, 8))
                    continue
                raise MarketDataError("Binance public market-data network request failed") from exc
            except ValueError as exc:
                raise MarketDataError("Binance returned invalid JSON market data") from exc
        raise MarketDataError("Binance public market-data request exhausted retries")

    @property
    def volatility_priority(self) -> list[str]:
        """Eligible markets ranked by 24h high-low range as a percentage of last price."""
        return list(self._volatility_priority)

    @property
    def quote_volume_by_symbol(self) -> dict[str, float]:
        """Return the latest verified 24h quote turnover per futures symbol."""
        return dict(self._quote_volume_by_symbol)

    async def futures_klines(self, symbol: str, interval: str = "1h", limit: int = 200) -> list:
        return await self._get(
            self._futures, "/fapi/v1/klines",
            {"symbol": symbol.upper(), "interval": interval, "limit": min(max(limit, 1), 1500)},
        )

    async def futures_ticker(self, symbol: str) -> dict:
        return await self._get(
            self._futures, "/fapi/v1/ticker/price", {"symbol": symbol.upper()}
        )

    def begin_scan_cycle(self, order_flow_weight_budget: int = 100) -> None:
        """Reset the shared, weighted budget for candidate-only public trade data."""
        self._order_flow_weight_budget = max(0, int(order_flow_weight_budget))
        self._order_flow_weight_used = 0

    async def futures_aggregate_trades(
        self,
        symbol: str,
        start_time_ms: int,
        end_time_ms: int,
        *,
        limit: int = 1000,
        max_pages: int = 3,
    ) -> list[dict] | None:
        """Fetch a complete bounded public aggTrades window or abstain.

        Binance assigns IP weight 20 per request and requires a query window
        shorter than one hour. Each page consumes the shared scan-cycle budget.
        """
        start = int(start_time_ms)
        end = int(end_time_ms)
        if start < 0 or end <= start or end - start >= 3_600_000:
            raise ValueError("Aggregate-trade window must be positive and shorter than one hour")
        page_limit = min(max(int(limit), 1), 1000)
        pages_allowed = min(max(int(max_pages), 1), 3)
        trades: dict[int, dict] = {}
        from_id: int | None = None

        for page_index in range(pages_allowed):
            if self._order_flow_weight_used + 20 > self._order_flow_weight_budget:
                return None
            self._order_flow_weight_used += 20
            params: dict[str, typing.Any] = {
                "symbol": symbol.upper(),
                "limit": page_limit,
            }
            if from_id is None:
                params.update({"startTime": start, "endTime": end})
            else:
                params["fromId"] = from_id
            rows = await self._get(self._futures, "/fapi/v1/aggTrades", params)
            if not isinstance(rows, list):
                return None
            in_window = []
            for row in rows:
                try:
                    trade_time = int(row["T"])
                    trade_id = int(row["a"])
                except (KeyError, TypeError, ValueError, OverflowError):
                    return None
                if start <= trade_time <= end:
                    trades[trade_id] = row
                    in_window.append(row)
            if len(rows) < page_limit:
                return sorted(trades.values(), key=lambda item: int(item["a"]))
            last = rows[-1]
            last_time = int(last["T"])
            if last_time > end:
                return sorted(trades.values(), key=lambda item: int(item["a"]))
            from_id = int(last["a"]) + 1
            if page_index == pages_allowed - 1:
                return None
            if not in_window and last_time >= end:
                return sorted(trades.values(), key=lambda item: int(item["a"]))
        return None

    async def tradable_universe(
        self,
        force_refresh: bool = False,
        min_quote_volume_usdt: float = 50_000_000,
        min_listing_age_days: int = 90,
        max_symbols: int = 30,
    ) -> list[tuple[str, str]]:
        """Return only established, liquid active Binance USD-M perpetual crypto markets."""
        now = time.monotonic()
        if (
            not force_refresh
            and self._universe_cache
            and now - self._universe_cache[0] < self.UNIVERSE_CACHE_SECONDS
        ):
            return list(self._universe_cache[1])

        # Fail closed if exchange metadata or 24h turnover cannot be verified.
        payload, tickers = await asyncio.gather(
            self._get(self._futures, "/fapi/v1/exchangeInfo", {}),
            self._get(self._futures, "/fapi/v1/ticker/24hr", {}),
        )
        volumes: dict[str, float] = {}
        volatility: dict[str, float] = {}
        for ticker in tickers if isinstance(tickers, list) else []:
            try:
                symbol = str(ticker["symbol"]).upper()
                quote_volume = float(ticker["quoteVolume"])
                if math.isfinite(quote_volume) and quote_volume >= 0:
                    volumes[symbol] = quote_volume
                last_price = float(ticker.get("lastPrice", 0.0))
                high_price = float(ticker.get("highPrice", 0.0))
                low_price = float(ticker.get("lowPrice", 0.0))
                if (
                    math.isfinite(last_price) and math.isfinite(high_price)
                    and math.isfinite(low_price) and last_price > 0
                    and high_price >= low_price > 0
                ):
                    volatility[symbol] = (
                        (high_price - low_price) / last_price
                    ) * 100
            except (KeyError, TypeError, ValueError, OverflowError):
                continue

        self._quote_volume_by_symbol = volumes
        now_ms = int(time.time() * 1000)
        minimum_age_ms = max(0, int(min_listing_age_days)) * 86_400_000
        eligible: list[tuple[float, str]] = []
        for item in payload.get("symbols", []):
            symbol = str(item.get("symbol", "")).upper()
            if not (
                item.get("status") == "TRADING"
                and item.get("contractType") == "PERPETUAL"
                and item.get("quoteAsset") in self.FUTURES_QUOTE_ASSETS
                and item.get("baseAsset") not in self.NON_CRYPTO_BASE_ASSETS
                and item.get("baseAsset") not in self.FIAT_ASSETS
                and item.get("baseAsset") != item.get("quoteAsset")
            ):
                continue
            # Exclude recent listings and symbols without a verifiable listing date.
            try:
                onboard_ms = int(item["onboardDate"])
                age_ms = now_ms - onboard_ms
                quote_volume = volumes[symbol]
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if age_ms < minimum_age_ms or quote_volume < min_quote_volume_usdt:
                continue
            eligible.append((quote_volume, symbol))

        # Rank by actual 24h quote turnover, then cap the monitored universe.
        eligible.sort(key=lambda pair: (-pair[0], pair[1]))
        universe = [
            ("futures", symbol)
            for _, symbol in eligible[:max(1, int(max_symbols))]
        ]
        if not universe:
            raise MarketDataError(
                "Binance USD-M has no perpetual crypto markets meeting the configured "
                "listing-age and 24h quote-volume filters"
            )
        self._volatility_priority = [
            symbol for _, symbol in sorted(
                ((volatility.get(symbol, 0.0), symbol) for _, symbol in universe),
                key=lambda pair: (-pair[0], pair[1]),
            )
        ]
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
        """Validate, sort and deduplicate exchange candles before analysis."""
        by_timestamp: dict[int, dict[str, float | int]] = {}
        for row in rows:
            try:
                if len(row) < 6:
                    continue
                timestamp = int(row[0])
                open_price, high, low, close, volume = map(float, row[1:6])
                values = (open_price, high, low, close, volume)
                if (
                    timestamp < 0
                    or not all(math.isfinite(value) for value in values)
                    or high < max(open_price, close)
                    or low > min(open_price, close)
                    or high < low
                    or volume < 0
                ):
                    continue
                by_timestamp[timestamp] = {
                    "timestamp": timestamp,
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": volume,
                }
            except (TypeError, ValueError, OverflowError):
                continue
        return [by_timestamp[timestamp] for timestamp in sorted(by_timestamp)]
