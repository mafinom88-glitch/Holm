import pytest

from holm.fx import is_fx_symbol, normalize_fx_symbol


def test_gold_symbol():
    assert normalize_fx_symbol("XAU/USD") == "XAUUSD"


def test_fx_pair():
    assert normalize_fx_symbol("eur/usd") == "EURUSD"


def test_supported_pair_check():
    assert is_fx_symbol("GBPJPY")
    assert not is_fx_symbol("BTCUSD")


def test_invalid_symbol():
    with pytest.raises(ValueError):
        normalize_fx_symbol("BTCUSDT")
