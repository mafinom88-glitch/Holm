from types import SimpleNamespace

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
