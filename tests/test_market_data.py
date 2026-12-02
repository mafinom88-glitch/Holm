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
