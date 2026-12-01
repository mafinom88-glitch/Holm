from io import BytesIO

from holm.analysis import analyze_candles
from holm.chart import render_chart


def test_chart_renderer_returns_png_stream():
    rows = []
    price = 100.0
    for _ in range(40):
        price += 0.2
        rows.append({
            "open": price - 0.1, "high": price + 0.1,
            "low": price - 0.2, "close": price, "volume": 10.0,
        })
    analysis = analyze_candles("EURUSD", rows, volume_is_real=False)
    chart = render_chart(analysis)
    assert isinstance(chart, BytesIO)
    assert chart.read(8) == b"\x89PNG\r\n\x1a\n"
