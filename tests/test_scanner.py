from holm.analysis import Analysis
from holm.scanner import _combine_timeframes


def _analysis(direction="BUY", score=80):
    return Analysis("BTCUSDT", direction, score, "HIGH")


def test_daily_timeframe_participates_in_alignment():
    timeframes = ("15m", "1h", "4h", "1d")
    analyses = {timeframe: _analysis() for timeframe in timeframes}
    candles = {
        timeframe: [{"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1}]
        for timeframe in timeframes
    }
    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)
    assert result.direction == "BUY"
    assert any("1d" in item for item in result.evidence)


def test_daily_conflict_prevents_alert_plan():
    timeframes = ("15m", "1h", "4h", "1d")
    analyses = {timeframe: _analysis() for timeframe in timeframes}
    analyses["1d"] = _analysis("SELL", 80)
    candles = {
        timeframe: [{"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1}]
        for timeframe in timeframes
    }
    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)
    assert result.status == "NO_SIGNAL"
    assert result.plan is None
