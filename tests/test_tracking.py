from holm.tracking import evaluate_plan, followup_message, plan_key


def candle(opening, closing):
    return {"open": opening, "close": closing, "high": max(opening, closing) + 0.1,
            "low": min(opening, closing) - 0.1}


def test_buy_plan_zone_confirmation_and_terminal_levels():
    plan = {
        "direction": "BUY", "entry_low": 100.0, "entry_high": 101.0,
        "stop_loss": 99.0, "take_profit": 104.0,
    }
    assert evaluate_plan(plan, [candle(100.2, 100.7)])[0] == "ENTRY_CONFIRMED"
    assert evaluate_plan(plan, [candle(100.7, 100.3)])[0] == "ENTRY_ZONE_TOUCHED"
    assert evaluate_plan(plan, [candle(99.5, 98.9)])[0] == "STOP_TOUCHED"
    assert evaluate_plan(plan, [candle(99.5, 99.5)])[0] == "INVALIDATED"
    assert evaluate_plan(plan, [candle(103.8, 104.0)])[0] == "TARGET_REACHED"


def test_sell_plan_lifecycle_and_confirmation_sticks():
    plan = {
        "direction": "SELL", "entry_low": 100.0, "entry_high": 101.0,
        "stop_loss": 102.0, "take_profit": 96.0,
    }
    assert evaluate_plan(plan, [candle(100.8, 100.2)])[0] == "ENTRY_CONFIRMED"
    status, _ = evaluate_plan(plan, [candle(101.2, 101.4)], "ENTRY_CONFIRMED")
    assert status == "ENTRY_CONFIRMED"
    assert evaluate_plan(plan, [candle(101.5, 102.1)])[0] == "STOP_TOUCHED"
    assert evaluate_plan(plan, [candle(99.5, 95.9)])[0] == "TARGET_REACHED"


def test_plan_key_is_stable_and_followup_is_explicitly_read_only():
    plan = {"direction": "BUY", "entry_low": 1.1, "entry_high": 1.2}
    assert plan_key("EURUSD FX", plan) == plan_key("EURUSD FX", plan.copy())
    message = followup_message("EURUSD FX", "ENTRY_CONFIRMED", 1.15)
    assert "no order was placed" in message.lower()
