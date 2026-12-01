from __future__ import annotations

from io import BytesIO

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure


def render_chart(analysis) -> BytesIO | None:
    candles = analysis.chart_data
    if not candles:
        return None
    figure = Figure(figsize=(11, 6), dpi=130)
    axis = figure.add_subplot(111)
    start = max(0, len(candles) - 80)
    visible = candles[start:]
    for index, candle in enumerate(visible):
        opening, closing = float(candle["open"]), float(candle["close"])
        high, low = float(candle["high"]), float(candle["low"])
        rising = closing >= opening
        axis.vlines(index, low, high, linewidth=1)
        bottom = min(opening, closing)
        height = max(abs(closing - opening), max(abs(closing), 1.0) * 0.00002)
        axis.add_patch(
            __import__("matplotlib").patches.Rectangle(
                (index - 0.3, bottom), 0.6, height,
                fill=False, linewidth=1.2,
            )
        )
        if rising:
            axis.plot([index - 0.3, index + 0.3], [closing, closing], linewidth=1.4)
    last_close = float(visible[-1]["close"])
    axis.axhline(last_close, linestyle="--", linewidth=0.8)
    axis.set_title(f"{analysis.symbol} | {analysis.direction} | score {analysis.score}/100")
    axis.set_ylabel("Price")
    axis.set_xlabel("Recent hourly candles (oldest → newest)")
    axis.grid(True, alpha=0.2)
    figure.tight_layout()
    output = BytesIO()
    FigureCanvasAgg(figure).print_png(output)
    output.seek(0)
    return output
