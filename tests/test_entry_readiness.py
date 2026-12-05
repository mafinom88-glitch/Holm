from types import SimpleNamespace

from holm.telegram_bot import _entry_readiness_score, _near_ready_score


def _item(*, live_price=100.0, low=99.0, high=101.0, close=100.0, open_price=101.0):
    candle = {
        "timestamp": 0,
        "low": low,
        "high": high,
        "close": close,
        "open": open_price,
    }
    return SimpleNamespace(
        plan={
            "entry_low": 99.0, "entry_high": 101.0,
            "stop_loss": 104.0, "take_profit": 94.0,
        },
        chart_data=[candle, candle],
        live_price=live_price,
        direction="SELL",
    )


def test_entry_readiness_is_condition_completion_not_win_probability():
    assert _entry_readiness_score(_item(), "15m", now_ms=2_000_000) == 100


def test_price_outside_zone_reduces_readiness_and_keeps_waiting():
    item = _item(live_price=102.0)
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 80


def test_missing_retest_reduces_readiness():
    item = _item(low=102.0, high=103.0, close=102.5)
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 85


def test_missing_confirmation_direction_reduces_readiness():
    item = _item(open_price=99.0, close=100.0)
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 85
    assert _near_ready_score(item, "15m", now_ms=2_000_000) == 95


def test_missing_live_price_cannot_be_ready():
    item = _item(live_price=None)
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 70



def test_two_missing_soft_confirmations_are_scored_90_for_near_ready():
    item = _item(low=99.0, high=102.0, close=102.0, open_price=101.0)
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 85
    assert _near_ready_score(item, "15m", now_ms=2_000_000) == 90


def test_invalid_risk_geometry_never_reaches_near_ready():
    item = _item()
    item.plan["stop_loss"] = 100.0
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 100
    assert _near_ready_score(item, "15m", now_ms=2_000_000) == 0


def test_missing_plan_has_no_entry_readiness():
    item = _item()
    item.plan = None
    assert _entry_readiness_score(item, "15m", now_ms=2_000_000) == 0
