from holm.analysis import (
    _directional_unfilled_fvg,
    _fvg_evidence,
    _order_block_candidate,
    analyze_candles,
)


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


def _flat_candles(count=70):
    return [
        {"open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "volume": 100.0}
        for _ in range(count)
    ]


def _insert_bullish_gap(rows, index, lower):
    rows[index] = {
        "open": lower - 0.1, "high": lower, "low": lower - 0.2,
        "close": lower - 0.05, "volume": 100.0,
    }
    rows[index + 1] = {
        "open": lower, "high": lower + 0.8, "low": lower - 0.1,
        "close": lower + 0.7, "volume": 200.0,
    }
    upper = lower + 0.3
    rows[index + 2] = {
        "open": upper + 0.05, "high": upper + 0.2, "low": upper,
        "close": upper + 0.1, "volume": 100.0,
    }
    return lower, upper


def test_fvg_evidence_is_directional_and_excludes_neutral():
    rows = _flat_candles()
    _insert_bullish_gap(rows, 55, 99.8)
    assert _fvg_evidence(rows, "BUY")
    assert _fvg_evidence(rows, "SELL") == []
    assert _fvg_evidence(rows, "NEUTRAL") == []


def test_fvg_evidence_excludes_fully_mitigated_zone():
    rows = _flat_candles()
    lower, _ = _insert_bullish_gap(rows, 55, 99.8)
    rows[-1]["low"] = lower
    assert _fvg_evidence(rows, "BUY") == []


def test_fvg_evidence_returns_newest_zones_only():
    rows = candles()
    notes = _fvg_evidence(rows, "BUY")
    assert len(notes) == 2
    assert "111.65-111.75" in notes[0]
    assert "111.8-111.9" in notes[1]


def test_directional_fvg_search_prefers_newest_valid_zone():
    rows = candles()
    # Two separated bullish displacement gaps; the later one must be selected.
    for index, base in ((50, 105.0), (65, 108.0)):
        rows[index] = {
            "open": base - 0.1, "high": base, "low": base - 0.2,
            "close": base - 0.05, "volume": 100.0,
        }
        rows[index + 1] = {
            "open": base, "high": base + 2.0, "low": base - 0.1,
            "close": base + 1.8, "volume": 100.0,
        }
        rows[index + 2] = {
            "open": base + 2.1, "high": base + 2.3, "low": base + 2.0,
            "close": base + 2.2, "volume": 100.0,
        }
    note = _directional_unfilled_fvg(rows, "BUY")
    assert note is not None
    assert "108-110" in note


def test_neutral_direction_reports_exact_mean_condition():
    rows = candles()
    # Set the final close equal to the mean of the preceding eight closes.
    # This makes close == fast mean after the final candle is included.
    fast = sum(row["close"] for row in rows[-9:-1]) / 8
    rows[-1]["close"] = fast
    rows[-1]["open"] = fast - 0.02
    rows[-1]["high"] = fast + 0.05
    rows[-1]["low"] = fast - 0.05
    result = analyze_candles("TEST", rows)
    assert result.direction == "NEUTRAL"
    assert result.direction_reason == "direction_close_not_above_fast_mean"


def test_score_components_sum_to_reported_score():
    result = analyze_candles("BTCUSDT", candles())
    assert sum(result.score_components.values()) == result.score
    assert len(result.score_components) == 7


def test_flat_market_exposes_neutral_reason_without_creating_signal():
    rows = _flat_candles()
    result = analyze_candles("TEST", rows)
    assert result.direction == "NEUTRAL"
    assert result.direction_reason == "direction_neutral_fast_slow_equal"
    assert result.status == "NO_SIGNAL"
    assert result.score == 0
