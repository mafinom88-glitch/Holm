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
async def test_tradable_universe_discovers_active_spot_and_usdm_perpetuals(monkeypatch):
    client = BinancePublicClient()
    calls = 0

    async def fake_get(base, path, params):
        nonlocal calls
        calls += 1
        if path == "/api/v3/exchangeInfo":
            return {"symbols": [
                {
                    "symbol": "BTCUSDT", "status": "TRADING",
                    "isSpotTradingAllowed": True, "baseAsset": "BTC", "quoteAsset": "USDT",
                },
                {
                    "symbol": "PAUSEDUSDT", "status": "BREAK",
                    "isSpotTradingAllowed": True, "baseAsset": "PAUSED", "quoteAsset": "USDT",
                },
                {
                    "symbol": "BTCEUR", "status": "TRADING",
                    "isSpotTradingAllowed": True, "baseAsset": "BTC", "quoteAsset": "EUR",
                },
            ]}
        return {"symbols": [
            {
                "symbol": "ETHUSDT", "status": "TRADING",
                "contractType": "PERPETUAL", "baseAsset": "ETH", "quoteAsset": "USDT",
            },
            {
                "symbol": "BTCUSDT_ quarterly", "status": "TRADING",
                "contractType": "CURRENT_QUARTER", "baseAsset": "BTC", "quoteAsset": "USDT",
            },
            {
                "symbol": "EURUSDT", "status": "TRADING",
                "contractType": "PERPETUAL", "baseAsset": "EUR", "quoteAsset": "USDT",
            },
            {
                "symbol": "NVDAUSDT", "status": "TRADING",
                "contractType": "PERPETUAL", "baseAsset": "NVDA", "quoteAsset": "USDT",
            },
        ]}

    monkeypatch.setattr(client, "_get", fake_get)
    universe = await client.tradable_universe()
    assert universe == [
        ("futures", "ETHUSDT"), ("spot", "BTCEUR"), ("spot", "BTCUSDT")
    ]
    assert calls == 2
    assert await client.tradable_universe() == universe
    assert calls == 2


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

    assert await client._get("https://api.binance.com", "/api/v3/time", {}) == {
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
