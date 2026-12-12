import importlib.util

from holm.market_data import BinancePublicClient


def test_removed_forex_modules_are_not_importable():
    assert importlib.util.find_spec("holm.fx") is None
    assert importlib.util.find_spec("holm.fx_data") is None


def test_market_data_client_exposes_futures_only():
    assert hasattr(BinancePublicClient, "futures_klines")
    assert not hasattr(BinancePublicClient, "spot_klines")
    assert not hasattr(BinancePublicClient, "spot_ticker")
