from holm.analysis import _order_block_candidate, analyze_candles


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


def test_directional_unfilled_fvg_contributes_quality_evidence():
    rows = candles()
    rows[70]["high"] = rows[70]["close"] + 0.05
    rows[71]["open"] = rows[70]["close"]
    rows[71]["close"] = rows[71]["open"] + 1.0
    rows[71]["high"] = rows[71]["close"] + 0.1
    rows[71]["low"] = rows[71]["open"] - 0.1
    rows[72]["low"] = rows[71]["close"] + 0.2
    rows[72]["high"] = rows[72]["low"] + 0.2
    rows[72]["open"] = rows[72]["low"] + 0.05
    rows[72]["close"] = rows[72]["low"] + 0.15
    result = analyze_candles("BTCUSDT", rows)
    assert any("Unfilled bullish FVG" in note for note in result.evidence)


def test_fvg_filled_to_its_far_edge_does_not_contribute():
    rows = candles()
    rows[70]["high"] = rows[70]["close"] + 0.05
    rows[71]["open"] = rows[70]["close"]
    rows[71]["close"] = rows[71]["open"] + 1.0
    rows[71]["high"] = rows[71]["close"] + 0.1
    rows[71]["low"] = rows[71]["open"] - 0.1
    rows[72]["low"] = rows[71]["close"] + 0.2
    rows[72]["high"] = rows[72]["low"] + 0.2
    rows[72]["open"] = rows[72]["low"] + 0.05
    rows[72]["close"] = rows[72]["low"] + 0.15
    rows[-1]["low"] = rows[70]["high"] - 0.01
    result = analyze_candles("BTCUSDT", rows)
    assert not any("Unfilled bullish FVG" in note for note in result.evidence)


def test_order_block_candidate_requires_strong_displacement():
    rows = candles()
    rows[-2]["open"] = rows[-2]["close"] + 0.1
    rows[-2]["high"] = rows[-2]["open"] + 0.1
    rows[-2]["low"] = rows[-2]["close"] - 0.1
    previous_high = max(row["high"] for row in rows[-21:-1])
    rows[-1]["open"] = previous_high - 0.5
    rows[-1]["close"] = previous_high + 0.5
    rows[-1]["high"] = previous_high + 0.6
    rows[-1]["low"] = previous_high - 0.6
    result = analyze_candles("BTCUSDT", rows)
    assert any("Candidate bullish OB" in note for note in result.evidence)



def test_order_block_evidence_must_match_analysis_direction():
    rows = candles()
    rows[-2]["open"] = rows[-2]["close"] + 0.1
    rows[-2]["high"] = rows[-2]["open"] + 0.1
    rows[-2]["low"] = rows[-2]["close"] - 0.1
    previous_high = max(row["high"] for row in rows[-21:-1])
    rows[-1]["open"] = previous_high - 0.5
    rows[-1]["close"] = previous_high + 0.5
    rows[-1]["high"] = previous_high + 0.6
    rows[-1]["low"] = previous_high - 0.6
    assert _order_block_candidate(rows, "BUY") is not None
    assert _order_block_candidate(rows, "SELL") is None
    assert _order_block_candidate(rows, "NEUTRAL") is None


def test_score_breakdown_accounts_for_every_awarded_point():
    result = analyze_candles("BTCUSDT", candles())
    assert result.score_breakdown
    assert sum(result.score_breakdown.values()) == result.score
    assert set(result.score_breakdown).issubset({
        "mean_alignment", "range_breakout", "volume_expansion",
        "swing_structure", "liquidity_sweep",
        "directional_unfilled_fvg", "order_block",
    })
