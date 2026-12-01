from holm.fx_data import TwelveDataClient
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
