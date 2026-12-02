import asyncio

import pytest

from holm.fx_data import FXMarketDataError, TwelveDataClient
from holm.scanner import FX_TIMEFRAMES


def test_provider_symbol_normalization():
    assert TwelveDataClient.provider_symbol("EURUSD") == "EUR/USD"
    assert TwelveDataClient.provider_symbol("XAU/USD") == "XAU/USD"


def test_twelve_data_uses_its_supported_interval_names():
    assert [provider_interval for _, provider_interval, _ in FX_TIMEFRAMES] == [
        "15min", "1h", "4h", "1day"
    ]


def test_daily_timeframe_is_present_for_crypto_and_fx():
    from holm.scanner import TIMEFRAMES

    assert ("1d", "1d", 86400) in TIMEFRAMES
    assert ("1d", "1day", 86400) in FX_TIMEFRAMES


def test_normalize_values_sets_utc_and_no_fake_volume():
    rows = [{
        "datetime": "2026-12-01 12:00:00",
        "open": "2000.1",
        "high": "2001.0",
        "low": "1999.8",
        "close": "2000.7",
    }]
    result = TwelveDataClient.normalize_values(rows)
    assert result[0]["volume"] == 0.0
    assert result[0]["timestamp"] > 0


@pytest.mark.asyncio
async def test_identical_concurrent_requests_share_cached_result(monkeypatch, tmp_path):
    client = TwelveDataClient("test-key", db_path=tmp_path / "credits.sqlite3")
    calls = 0
    candles = [{"timestamp": 1, "open": 1.0, "high": 2.0, "low": 1.0, "close": 2.0}]

    async def fake_fetch(params):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return candles

    monkeypatch.setattr(client, "_fetch_time_series", fake_fetch)
    first, second = await asyncio.gather(
        client.time_series("EURUSD", "1day"),
        client.time_series("EURUSD", "1day"),
    )

    assert calls == 1
    assert first == second
    assert first is not second


@pytest.mark.asyncio
async def test_rate_limit_response_enters_cooldown(monkeypatch, tmp_path):
    client = TwelveDataClient("test-key", db_path=tmp_path / "credits.sqlite3")
    calls = 0

    async def rate_limited_fetch(params):
        nonlocal calls
        calls += 1
        raise FXMarketDataError("Twelve Data returned HTTP 429")

    monkeypatch.setattr(client, "_fetch_time_series", rate_limited_fetch)
    with pytest.raises(FXMarketDataError, match="HTTP 429"):
        await client.time_series("EURUSD", "1day")
    with pytest.raises(FXMarketDataError, match="cooldown"):
        await client.time_series("GBPUSD", "1day")

    assert calls == 1


def test_future_daily_candles_are_excluded_without_losing_last_valid_bar():
    from holm.scanner import _exclude_future_daily_candles

    now_ms = 1_800_000_000_000
    candles = [
        {"timestamp": now_ms - 86_400_000, "close": 1.0},
        {"timestamp": now_ms + 86_400_000, "close": 2.0},
    ]

    assert _exclude_future_daily_candles(candles, now_ms) == candles[:1]
    assert _exclude_future_daily_candles(candles[1:], now_ms) == []


@pytest.mark.asyncio
async def test_forex_catalog_discovers_supported_pairs_and_caches(monkeypatch, tmp_path):
    client = TwelveDataClient("test-key", db_path=tmp_path / "credits.sqlite3")
    calls = 0

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [
                {"symbol": "EUR/USD"},
                {"symbol": "USD/JPY"},
                {"symbol": "EUR/TRY"},
                {"symbol": "ABC/XYZ"},
            ]}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            return FakeResponse()

    monkeypatch.setattr("holm.fx_data.httpx.AsyncClient", FakeAsyncClient)
    symbols = await client.available_forex_symbols()
    assert symbols == ["EURTRY", "EURUSD", "USDJPY", "XAUUSD"]
    assert await client.available_forex_symbols() == symbols
    assert calls == 1


@pytest.mark.asyncio
async def test_daily_credit_budget_stops_new_provider_requests(monkeypatch, tmp_path):
    client = TwelveDataClient("test-key", db_path=tmp_path / "credits.sqlite3")
    client._daily_request_count = client.DAILY_CREDIT_BUDGET
    calls = 0

    async def fake_fetch(params):
        nonlocal calls
        calls += 1
        return []

    monkeypatch.setattr(client, "_fetch_time_series", fake_fetch)
    with pytest.raises(FXMarketDataError, match="daily FX API credit budget"):
        await client.time_series("EURUSD", "1day")
    assert calls == 0


@pytest.mark.asyncio
async def test_price_fetches_and_caches_live_provider_quote(monkeypatch, tmp_path):
    client = TwelveDataClient("test-key", db_path=tmp_path / "credits.sqlite3")
    calls = 0

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"price": "1.08321"}

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, params=None, headers=None):
            nonlocal calls
            calls += 1
            assert url.endswith("/price")
            assert params == {"symbol": "EUR/USD"}
            return FakeResponse()

    monkeypatch.setattr("holm.fx_data.httpx.AsyncClient", FakeAsyncClient)

    first = await client.price("EURUSD")
    second = await client.price("EURUSD")

    assert first == second == 1.08321
    assert calls == 1


@pytest.mark.asyncio
async def test_daily_credit_budget_persists_across_client_restarts(tmp_path):
    database = tmp_path / "holm.sqlite3"
    first = TwelveDataClient("test-key", db_path=database)
    first.DAILY_CREDIT_BUDGET = 2

    first._reserve_daily_credit()
    first._reserve_daily_credit()

    restarted = TwelveDataClient("test-key", db_path=database)
    restarted.DAILY_CREDIT_BUDGET = 2
    with pytest.raises(FXMarketDataError, match="daily FX API credit budget"):
        restarted._reserve_daily_credit()


def test_normalize_values_rejects_invalid_ohlc_and_deduplicates():
    rows = [
        {
            "datetime": "2026-12-01 12:00:00",
            "open": "1.1", "high": "1.3", "low": "1.0", "close": "1.2",
        },
        {
            "datetime": "2026-12-01 11:00:00",
            "open": "1.0", "high": "1.2", "low": "0.9", "close": "1.1",
        },
        {
            "datetime": "2026-12-01 12:00:00",
            "open": "1.15", "high": "1.35", "low": "1.05", "close": "1.25",
        },
        {
            "datetime": "2026-12-01 13:00:00",
            "open": "1.2", "high": "1.1", "low": "1.0", "close": "1.05",
        },
        {
            "datetime": "2026-12-01 14:00:00",
            "open": "nan", "high": "1.4", "low": "1.1", "close": "1.3",
        },
    ]

    result = TwelveDataClient.normalize_values(rows)

    assert len(result) == 2
    assert result[0]["timestamp"] < result[1]["timestamp"]
    assert result[-1]["open"] == 1.15
