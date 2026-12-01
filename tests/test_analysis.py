from holm.analysis import analyze_candles


def candles(count=80, trend=1.0):
    rows, price = [], 100.0
    for i in range(count):
        price += trend * 0.15
        rows.append({"open": price - 0.05, "high": price + 0.1, "low": price - 0.1,
                     "close": price, "volume": 100.0 if i < count - 1 else 200.0})
    return rows


def test_insufficient_data_returns_no_signal():
    result = analyze_candles("BTCUSDT", candles(10))
    assert result.status == "NO_SIGNAL"
    assert result.score == 0


def test_analysis_never_claims_guaranteed_profit():
    result = analyze_candles("BTCUSDT", candles())
    assert result.status in {"NO_SIGNAL", "ALERT_CANDIDATE"}
    assert any("not a guarantee" in note for note in result.cautions)


def test_flat_market_does_not_emit_directional_signal():
    rows = [{"open": 10, "high": 10.1, "low": 9.9, "close": 10, "volume": 100} for _ in range(50)]
    result = analyze_candles("TEST", rows)
    assert result.direction == "NEUTRAL"
    assert result.status == "NO_SIGNAL"


def test_candidate_fvg_is_reported_as_evidence():
    result = analyze_candles("BTCUSDT", candles())
    assert any("FVG" in note for note in result.evidence)


def test_invalid_ohlc_is_rejected():
    rows = candles()
    rows[-1]["high"] = rows[-1]["close"] - 1
    result = analyze_candles("BTCUSDT", rows)
    assert result.quality == "INVALID_DATA"
    assert result.status == "NO_SIGNAL"
