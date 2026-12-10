from __future__ import annotations

import pytest

from holm.market_data import BinancePublicClient


@pytest.mark.asyncio
async def test_futures_aggregate_trades_uses_public_usdm_endpoint(monkeypatch):
    client = BinancePublicClient()
    calls = []

    async def fake_get(base, path, params):
        calls.append((base, path, params))
        return [{"q": "2.5", "m": False}]

    monkeypatch.setattr(client, "_get", fake_get)
    result = await client.futures_aggregate_trades(
        "btcusdt", 1_700_000_000_000, 1_700_000_060_000, limit=500
    )

    assert result == [{"q": "2.5", "m": False}]
    assert calls == [(
        "https://fapi.binance.com",
        "/fapi/v1/aggTrades",
        {
            "symbol": "BTCUSDT",
            "startTime": 1_700_000_000_000,
            "endTime": 1_700_000_060_000,
            "limit": 500,
        },
    )]


@pytest.mark.asyncio
async def test_futures_aggregate_trades_caps_limit_at_binance_max(monkeypatch):
    client = BinancePublicClient()
    captured = {}

    async def fake_get(base, path, params):
        captured.update(params)
        return []

    monkeypatch.setattr(client, "_get", fake_get)
    await client.futures_aggregate_trades("ETHUSDT", 100, 200, limit=5000)

    assert captured["limit"] == 1000
