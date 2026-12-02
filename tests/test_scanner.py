from holm.analysis import Analysis
from holm.scanner import _combine_timeframes


def _analysis(direction="BUY", score=80):
    return Analysis("BTCUSDT", direction, score, "HIGH")


def _candles():
    return [
        {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 10}
        for _ in range(50)
    ]


def test_opposing_timeframes_keep_independent_opportunities(monkeypatch):
    import holm.scanner as scanner

    def fake_plan(direction, candles, timeframe):
        return {
            "direction": direction,
            "entry_low": 100,
            "entry_high": 101,
            "stop_loss": 99 if direction == "BUY" else 102,
            "take_profit": 104 if direction == "BUY" else 97,
            "risk_reward": 2.0,
            "target_source": "test",
            "entry_condition": "test condition",
            "invalidation": f"{timeframe} close invalidates setup",
            "basis": timeframe,
        }

    monkeypatch.setattr(scanner, "build_trade_plan", fake_plan)
    timeframes = ("15m", "1h", "4h", "1d")
    analyses = {
        "15m": _analysis("BUY"),
        "1h": _analysis("SELL"),
        "4h": _analysis("SELL"),
        "1d": _analysis("BUY"),
    }
    candles = {timeframe: _candles() for timeframe in timeframes}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.status == "ALERT_CANDIDATE"
    assert result.timeframe_analyses["15m"].direction == "BUY"
    assert result.timeframe_analyses["1h"].direction == "SELL"
    assert result.timeframe_analyses["4h"].direction == "SELL"
    assert result.timeframe_analyses["1d"].direction == "BUY"
    assert all(
        item.status == "ALERT_CANDIDATE" and item.plan
        for item in result.timeframe_analyses.values()
    )
    assert any(
        "Different timeframes show opposing opportunities" in item
        for item in result.cautions
    )


def test_missing_timeframe_does_not_veto_other_valid_frames(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(
        scanner, "build_trade_plan",
        lambda direction, candles, timeframe: {"direction": direction, "basis": timeframe},
    )
    analyses = {
        "15m": _analysis("BUY"),
        "1h": _analysis("SELL"),
        "4h": _analysis("SELL"),
    }
    candles = {timeframe: _candles() for timeframe in analyses}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.timeframe_analyses["1d"].status == "NO_DATA"
    assert result.timeframe_analyses["15m"].status == "ALERT_CANDIDATE"
    assert result.timeframe_analyses["1h"].status == "ALERT_CANDIDATE"
    assert result.status == "ALERT_CANDIDATE"


def test_no_plan_means_no_alert_even_when_score_is_high(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(scanner, "build_trade_plan", lambda *args: None)
    analyses = {timeframe: _analysis("BUY") for timeframe in ("15m", "1h", "4h", "1d")}
    candles = {timeframe: _candles() for timeframe in analyses}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.status == "NO_SIGNAL"
    assert all(item.status == "NO_SIGNAL" for item in result.timeframe_analyses.values())
