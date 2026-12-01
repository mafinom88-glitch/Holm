import pytest

from holm.fx import normalize_fx_symbol


def test_gold_symbol():
    assert normalize_fx_symbol("XAU/USD") == "XAUUSD"


def test_fx_pair():
    assert normalize_fx_symbol("eur/usd") == "EURUSD"


def test_invalid_symbol():
    with pytest.raises(ValueError):
        normalize_fx_symbol("BTCUSDT")
