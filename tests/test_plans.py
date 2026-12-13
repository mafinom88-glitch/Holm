from holm.plans import build_trade_plan


def trending_candles(count=80, direction=1):
    rows = []
    price = 100.0
    for _ in range(count):
        price += direction * 0.15
        rows.append({
            "open": price - direction * 0.05,
            "high": price + 0.1,
            "low": price - 0.1,
            "close": price,
            "volume": 100.0,
        })
    return rows


def test_bullish_plan_uses_fvg_and_structural_risk():
    plan = build_trade_plan("BUY", trending_candles())
    assert plan is not None
    assert plan["entry_low"] < plan["entry_high"]
    assert plan["fvg_low"] == plan["entry_low"]
    assert plan["fvg_high"] == plan["entry_high"]
    assert plan["stop_loss"] < plan["entry_low"]
    assert plan["take_profit"] > plan["entry_high"]
    assert plan["risk_reward"] >= 1.5


def test_bearish_plan_uses_fvg_and_structural_risk():
    plan = build_trade_plan("SELL", trending_candles(direction=-1))
    assert plan is not None
    assert plan["entry_low"] < plan["entry_high"]
    assert plan["fvg_low"] == plan["entry_low"]
    assert plan["fvg_high"] == plan["entry_high"]
    assert plan["stop_loss"] > plan["entry_high"]
    assert plan["take_profit"] < plan["entry_low"]
    assert plan["risk_reward"] >= 1.5


def test_plan_requires_directional_bias_and_sufficient_history():
    assert build_trade_plan("NEUTRAL", trending_candles()) is None
    assert build_trade_plan("BUY", trending_candles(20)) is None


def test_plan_rejection_diagnostics_distinguish_missing_fvg():
    rows = [{
        "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 10.0
    } for _ in range(60)]
    diagnostics = {}
    assert build_trade_plan("BUY", rows, diagnostics=diagnostics) is None
    assert diagnostics["reason"] == "no_unfilled_directional_fvg"


def test_plan_rejection_diagnostics_distinguish_direction_and_history():
    diagnostics = {}
    assert build_trade_plan("NEUTRAL", trending_candles(), diagnostics=diagnostics) is None
    assert diagnostics["reason"] == "invalid_direction"
    diagnostics.clear()
    assert build_trade_plan("BUY", trending_candles(20), diagnostics=diagnostics) is None
    assert diagnostics["reason"] == "insufficient_candles"


def test_flat_market_does_not_create_fvg_plan():
    rows = [{
        "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 10.0
    } for _ in range(60)]
    assert build_trade_plan("BUY", rows) is None


def test_plan_invalidation_uses_its_own_timeframe():
    plan = build_trade_plan("BUY", trending_candles(), timeframe="15m")
    assert plan is not None
    assert plan["invalidation"].startswith("15m close below")
    assert plan["basis"].startswith("15m ")
