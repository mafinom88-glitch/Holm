from __future__ import annotations

import httpx
import pytest

from holm.forward_market_data import (
    capture_cutoff_ms,
    fetch_closed_klines,
)


def _row(open_ms: int, close_ms: int, *, close: str = "101") -> list[object]:
    return [
        open_ms, "100", "103", "99", close, "12", close_ms,
        "1200", 10, "5", "500", "0",
    ]


def test_fetch_uses_public_usdm_endpoint_and_excludes_unclosed_candles():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[
            _row(0, 899999),
            _row(900000, 1799999),
            _row(1800000, 2699999),
        ])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    rows = fetch_closed_klines(
        "btcusdt", "15m", cutoff_ms=1799999, start_ms=0, client=client
    )
    client.close()

    assert [row["timestamp"] for row in rows] == [0, 900000]
    assert requests[0].url.host == "fapi.binance.com"
    assert requests[0].url.path == "/fapi/v1/klines"
    assert requests[0].url.params["symbol"] == "BTCUSDT"
    assert requests[0].url.params["interval"] == "15m"
    assert requests[0].url.params["endTime"] == "1799999"


def test_duplicate_timestamps_are_deduplicated_and_sorted():
    payload = [_row(900000, 1799999), _row(0, 899999), _row(0, 899999, close="102")]
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload)
    ))
    rows = fetch_closed_klines("ETHUSDT", "15m", cutoff_ms=1799999, client=client)
    client.close()
    assert [row["timestamp"] for row in rows] == [0, 900000]
    assert rows[0]["close"] == 102.0


@pytest.mark.parametrize(
    ("symbol", "interval", "limit"),
    [
        ("BTCUSDT", "5m", 10),
        ("BTCBUSD", "15m", 10),
        ("BTCUSDT", "15m", 1501),
    ],
)
def test_rejects_unsupported_market_interval_or_limit(symbol, interval, limit):
    with pytest.raises(ValueError):
        fetch_closed_klines(
            symbol, interval, cutoff_ms=1_000_000, limit=limit,
            client=httpx.Client(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=[])
            )),
        )


def test_malformed_ohlcv_fails_closed():
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[_row(0, 899999, close="NaN")])
    ))
    with pytest.raises(ValueError, match="OHLCV"):
        fetch_closed_klines("BTCUSDT", "15m", cutoff_ms=899999, client=client)
    client.close()


def test_cutoff_requires_timezone_aware_datetime():
    from datetime import datetime

    with pytest.raises(ValueError, match="timezone-aware"):
        capture_cutoff_ms(datetime(2026, 12, 6))

def test_fetch_next_bar_open_uses_first_bar_after_signal_close():
    from holm.forward_market_data import fetch_next_bar_open

    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[_row(900000, 1799999)])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    price = fetch_next_bar_open(
        "BTCUSDT", "15m", signal_close_ms=899999,
        cutoff_ms=1_000_000, client=client,
    )
    client.close()
    assert price == 100.0
    assert requests[0].url.params["startTime"] == "900000"
    assert requests[0].url.params["endTime"] == "1000000"
    assert requests[0].url.params["limit"] == "1"


def test_fetch_next_bar_open_returns_none_before_next_bar_starts():
    from holm.forward_market_data import fetch_next_bar_open

    assert fetch_next_bar_open(
        "BTCUSDT", "15m", signal_close_ms=899999,
        cutoff_ms=899999,
    ) is None


def test_fetch_next_bar_open_rejects_misaligned_or_invalid_price():
    from holm.forward_market_data import fetch_next_bar_open

    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[_row(900001, 1800000)])
    ))
    with pytest.raises(ValueError, match="missing or misaligned"):
        fetch_next_bar_open(
            "BTCUSDT", "15m", signal_close_ms=899999,
            cutoff_ms=1_000_000, client=client,
        )
    client.close()
