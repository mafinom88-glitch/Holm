from types import SimpleNamespace

import pytest

import holm.telegram_bot as telegram_bot
from holm.telegram_bot import _render


def test_report_is_arabic_and_includes_historical_win_rate_disclaimer():
    result = SimpleNamespace(
        symbol="BTCUSDT Spot",
        direction="BUY",
        score=82,
        quality="HIGH",
        status="NO_SIGNAL",
        evidence=["Short-term mean alignment supports BUY"],
        cautions=["Probabilistic analysis, not a guarantee or execution instruction"],
        plan=None,
    )
    report = _render(result)
    assert "الاتجاه: شراء" in report
    assert "الأدلة الفنية" in report
    assert "نسبة النجاح التاريخية: غير متاحة" in report
    assert "لا ينفذ صفقات" in report


@pytest.mark.asyncio
async def test_proactive_alerts_send_once_per_setup_change(monkeypatch):
    sent = []

    async def fake_send_result(bot, chat_id, result, news):
        sent.append((chat_id, result.symbol))

    monkeypatch.setattr(telegram_bot, "_send_result", fake_send_result)
    monkeypatch.setattr(telegram_bot, "_news_for_result", lambda app, result: [])
    app = SimpleNamespace(
        bot=object(),
        bot_data={
            "settings": SimpleNamespace(allowed_chat_ids={123}),
            "active_alerts": {},
        },
    )
    plan = {
        "entry_low": 100.0, "entry_high": 101.0, "stop_loss": 99.0,
        "take_profit": 104.0, "risk_reward": 2.0,
    }
    frame = SimpleNamespace(status="ALERT_CANDIDATE", plan=plan, direction="BUY")
    result = SimpleNamespace(
        symbol="AAAUSDT Spot",
        timeframe_analyses={"15m": frame},
    )

    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert len(sent) == 1

    frame.plan = {**plan, "take_profit": 105.0}
    await telegram_bot._send_changed_opportunities(app, [result], "active_alerts")
    assert len(sent) == 2
