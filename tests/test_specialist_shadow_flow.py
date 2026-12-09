from __future__ import annotations

import runpy


def _normalize():
    namespace = runpy.run_path("scripts/run_specialist_shadow_validation.py")
    return namespace["normalize_klines"]


def test_shadow_kline_normalizer_preserves_taker_buy_base_volume():
    normalize_klines = _normalize()
    row = [1000, "10", "12", "9", "11", "100", 1999, "0", 42, "63", "0", "0"]

    result = normalize_klines([row])

    assert result[0]["volume"] == 100.0
    assert result[0]["taker_buy_volume"] == 63.0


def test_shadow_kline_normalizer_marks_missing_taker_buy_volume_unavailable():
    normalize_klines = _normalize()
    row = [1000, "10", "12", "9", "11", "100", 1999]

    result = normalize_klines([row])

    assert result[0]["taker_buy_volume"] is None
