from holm.config import Settings


def test_futures_scan_settings_have_safe_defaults():
    settings = Settings(_env_file=None)
    assert settings.crypto_symbols_per_cycle == 12
    assert settings.binance_futures_base_url == 'https://fapi.binance.com'
