import pytest

from holm.market_data import BinancePublicClient, _AnnouncementLinks


def test_normalize_klines():
    rows = [[1700000000000, "1", "3", "0.5", "2", "10"]]
    assert BinancePublicClient.normalize_klines(rows) == [{
        "timestamp": 1700000000000, "open": 1.0, "high": 3.0,
        "low": 0.5, "close": 2.0, "volume": 10.0,
    }]


def test_malformed_kline_is_skipped():
    assert BinancePublicClient.normalize_klines([["short"]]) == []

def test_scanner_uses_binance_supported_kline_intervals():
    from holm.scanner import TIMEFRAMES

    assert [api_interval for _, api_interval, _ in TIMEFRAMES] == ["15m", "1h", "4h", "1d"]


@pytest.mark.asyncio
async def test_tradable_universe_discovers_only_active_usdm_perpetuals(monkeypatch):
    client = BinancePublicClient()
    calls = []
    import time
    onboard = int(time.time() * 1000) - 120 * 86_400_000
    symbols = [
        {"symbol":"BTCUSDT","status":"TRADING","contractType":"PERPETUAL","baseAsset":"BTC","quoteAsset":"USDT","onboardDate":onboard},
        {"symbol":"ETHUSDC","status":"TRADING","contractType":"PERPETUAL","baseAsset":"ETH","quoteAsset":"USDC","onboardDate":onboard},
        {"symbol":"BTCUSDT_260626","status":"TRADING","contractType":"CURRENT_QUARTER","baseAsset":"BTC","quoteAsset":"USDT","onboardDate":onboard},
        {"symbol":"EURUSDT","status":"TRADING","contractType":"PERPETUAL","baseAsset":"EUR","quoteAsset":"USDT","onboardDate":onboard},
        {"symbol":"NVDAUSDT","status":"TRADING","contractType":"PERPETUAL","baseAsset":"NVDA","quoteAsset":"USDT","onboardDate":onboard},
    ]
    async def fake_get(base, path, params):
        calls.append((base, path))
        if path == "/fapi/v1/exchangeInfo":
            return {"symbols": symbols}
        return [
            {"symbol":"BTCUSDT","quoteVolume":"90000000"},
            {"symbol":"ETHUSDC","quoteVolume":"80000000"},
        ]
    monkeypatch.setattr(client, "_get", fake_get)
    universe = await client.tradable_universe()
    assert universe == [("futures","BTCUSDT"),("futures","ETHUSDC")]
    assert set(calls) == {
        (client._futures,"/fapi/v1/exchangeInfo"),
        (client._futures,"/fapi/v1/ticker/24hr"),
    }
    assert await client.tradable_universe() == universe
    assert len(calls) == 2


def test_binance_listing_parser_extracts_official_article_links():
    parser = _AnnouncementLinks()
    parser.feed(
        '<a href="/en/support/announcement/detail/abc">Binance Will List ABC</a>'
    )
    assert parser.links == [{
        "title": "Binance Will List ABC",
        "url": "https://www.binance.com/en/support/announcement/detail/abc",
    }]


@pytest.mark.asyncio
async def test_futures_ticker_uses_usdm_public_price_endpoint(monkeypatch):
    client = BinancePublicClient()

    async def fake_get(base, path, params):
        assert base == client._futures
        assert path == "/fapi/v1/ticker/price"
        assert params == {"symbol": "BTCUSDT"}
        return {"symbol": "BTCUSDT", "price": "65000.5"}

    monkeypatch.setattr(client, "_get", fake_get)

    assert await client.futures_ticker("btcusdt") == {
        "symbol": "BTCUSDT", "price": "65000.5"
    }


@pytest.mark.asyncio
async def test_binance_rate_limit_retries_after_shared_cooldown(monkeypatch):
    import httpx

    client = BinancePublicClient()
    calls = 0
    sleeps = []

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, params=None):
            nonlocal calls
            calls += 1
            request = httpx.Request("GET", url)
            if calls == 1:
                return httpx.Response(
                    429, headers={"Retry-After": "0"}, request=request
                )
            return httpx.Response(200, json={"ok": True}, request=request)

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("holm.market_data.httpx.AsyncClient", FakeAsyncClient)
    monkeypatch.setattr("holm.market_data.asyncio.sleep", fake_sleep)

    assert await client._get("https://fapi.binance.com", "/fapi/v1/time", {}) == {
        "ok": True
    }
    assert calls == 2
    assert sleeps and sleeps[0] > 0.9


def test_normalize_klines_sorts_deduplicates_and_skips_invalid_rows():
    rows = [
        [2000, "2", "4", "1", "3", "5"],
        [1000, "1", "2", "0.5", "1.5", "4"],
        [2000, "2.5", "4.5", "2", "4", "6"],
        [3000, "1", "0.5", "0.8", "0.9", "2"],
        [4000, "nan", "3", "1", "2", "1"],
    ]

    result = BinancePublicClient.normalize_klines(rows)

    assert [item["timestamp"] for item in result] == [1000, 2000]
    assert result[-1]["open"] == 2.5


@pytest.mark.asyncio
async def test_universe_excludes_low_volume_and_recently_listed_markets(monkeypatch):
    import time

    client = BinancePublicClient()
    now = int(time.time() * 1000)
    symbols = [
        {
            "symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL",
            "baseAsset": "BTC", "quoteAsset": "USDT",
            "onboardDate": now - 365 * 86_400_000,
        },
        {
            "symbol": "SMALLUSDT", "status": "TRADING", "contractType": "PERPETUAL",
            "baseAsset": "SMALL", "quoteAsset": "USDT",
            "onboardDate": now - 365 * 86_400_000,
        },
        {
            "symbol": "NEWUSDT", "status": "TRADING", "contractType": "PERPETUAL",
            "baseAsset": "NEW", "quoteAsset": "USDT",
            "onboardDate": now - 10 * 86_400_000,
        },
    ]

    async def fake_get(base, path, params):
        if path == "/fapi/v1/exchangeInfo":
            return {"symbols": symbols}
        return [
            {"symbol": "BTCUSDT", "quoteVolume": "100000000"},
            {"symbol": "SMALLUSDT", "quoteVolume": "1000000"},
            {"symbol": "NEWUSDT", "quoteVolume": "200000000"},
        ]

    monkeypatch.setattr(client, "_get", fake_get)
    assert await client.tradable_universe() == [("futures", "BTCUSDT")]



@pytest.mark.asyncio
async def test_universe_exposes_volatility_priority_only_for_eligible_symbols(monkeypatch):
    import time

    client = BinancePublicClient()
    onboard = int(time.time() * 1000) - 180 * 86_400_000
    symbols = [
        {
            "symbol": symbol, "status": "TRADING", "contractType": "PERPETUAL",
            "baseAsset": symbol.removesuffix("USDT"), "quoteAsset": "USDT",
            "onboardDate": onboard,
        }
        for symbol in ("BTCUSDT", "FASTUSDT", "NEWUSDT")
    ]

    async def fake_get(base, path, params):
        if path == "/fapi/v1/exchangeInfo":
            return {"symbols": symbols}
        return [
            {
                "symbol": "BTCUSDT", "quoteVolume": "90000000",
                "lastPrice": "100", "highPrice": "110", "lowPrice": "90",
            },
            {
                "symbol": "FASTUSDT", "quoteVolume": "80000000",
                "lastPrice": "90", "highPrice": "110", "lowPrice": "70",
            },
            {
                "symbol": "NEWUSDT", "quoteVolume": "10000000",
                "lastPrice": "100", "highPrice": "200", "lowPrice": "50",
            },
        ]

    monkeypatch.setattr(client, "_get", fake_get)
    universe = await client.tradable_universe()

    assert universe == [("futures", "BTCUSDT"), ("futures", "FASTUSDT")]
    assert client.volatility_priority == ["FASTUSDT", "BTCUSDT"]



@pytest.mark.asyncio
async def test_aggregate_trade_fetch_uses_public_endpoint_and_shared_weight_budget(monkeypatch):
    client = BinancePublicClient()
    client.begin_scan_cycle(20)
    calls = []

    async def fake_get(base, path, params):
        calls.append((base, path, params))
        return [{"a": 1, "p": "100", "q": "2", "m": False, "T": 900_000}]

    monkeypatch.setattr(client, "_get", fake_get)
    rows = await client.futures_aggregate_trades(
        "BTCUSDT", 900_000, 1_799_999,
    )

    assert len(rows) == 1
    assert calls[0][1] == "/fapi/v1/aggTrades"
    assert calls[0][2] == {
        "symbol": "BTCUSDT", "limit": 1000,
        "startTime": 900_000, "endTime": 1_799_999,
    }
    assert client._order_flow_weight_used == 20


@pytest.mark.asyncio
async def test_aggregate_trade_fetch_abstains_when_shared_weight_budget_is_exhausted(monkeypatch):
    client = BinancePublicClient()
    client.begin_scan_cycle(19)
    called = False

    async def fake_get(base, path, params):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(client, "_get", fake_get)
    result = await client.futures_aggregate_trades(
        "BTCUSDT", 900_000, 1_799_999,
    )
    assert result is None
    assert not called
    assert client._order_flow_weight_used == 0


@pytest.mark.asyncio
async def test_aggregate_trade_fetch_rejects_windows_of_one_hour_or_more():
    client = BinancePublicClient()
    with pytest.raises(ValueError):
        await client.futures_aggregate_trades(
            "BTCUSDT", 0, 3_600_000,
        )
