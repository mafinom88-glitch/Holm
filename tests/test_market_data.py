from holm.market_data import BinancePublicClient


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
