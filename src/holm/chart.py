from __future__ import annotations

from io import BytesIO

import matplotlib.patches as patches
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
        axis.vlines(index, low, high, linewidth=1)
        bottom = min(opening, closing)
        height = max(abs(closing - opening), max(abs(closing), 1.0) * 0.00002)
        axis.add_patch(patches.Rectangle(
            (index - 0.3, bottom), 0.6, height, fill=False, linewidth=1.2
        ))

    # Highlight recent three-candle Fair Value Gap candidates.
    for index in range(max(0, len(visible) - 20), len(visible) - 2):
        first, third = visible[index], visible[index + 2]
        if first["high"] < third["low"]:
            lower, upper = first["high"], third["low"]
            label = "Bullish FVG"
        elif first["low"] > third["high"]:
            lower, upper = third["high"], first["low"]
            label = "Bearish FVG"
        else:
            continue
        axis.add_patch(patches.Rectangle(
            (index, lower), len(visible) - index - 1, upper - lower,
            alpha=0.12, label=label if index == len(visible) - 3 else None
        ))

    # Plot confirmed local swing highs/lows as liquidity reference levels.
    for index in range(2, len(visible) - 2):
        high = visible[index]["high"]
        low = visible[index]["low"]
        if all(high > visible[j]["high"] for j in range(index - 2, index)) and all(
            high >= visible[j]["high"] for j in range(index + 1, index + 3)
        ):
            axis.axhline(high, linestyle=":", linewidth=0.7, alpha=0.5)
        if all(low < visible[j]["low"] for j in range(index - 2, index)) and all(
            low <= visible[j]["low"] for j in range(index + 1, index + 3)
        ):
            axis.axhline(low, linestyle=":", linewidth=0.7, alpha=0.5)

    if analysis.plan:
        plan = analysis.plan
        axis.axhspan(
            plan["entry_low"], plan["entry_high"], alpha=0.18, label="Conditional entry zone"
        )
        axis.axhline(plan["stop_loss"], linestyle="--", linewidth=1, label="Stop loss")
        axis.axhline(plan["take_profit"], linestyle="--", linewidth=1, label="Target")

    last_close = float(visible[-1]["close"])
    axis.axhline(last_close, linestyle="-.", linewidth=0.8, label="Latest close")
    axis.set_title(f"{analysis.symbol} | {analysis.direction} | score {analysis.score}/100")
    axis.set_ylabel("Price")
    timeframe = analysis.symbol.rsplit(" ", 1)[-1]
    if timeframe not in {"15m", "1h", "4h", "1d"}:
        timeframe = "1h"
    axis.set_xlabel(f"Recent {timeframe} candles (oldest → newest)")
    axis.grid(True, alpha=0.2)
    axis.legend(loc="best")
    figure.tight_layout()
    output = BytesIO()
    FigureCanvasAgg(figure).print_png(output)
    output.seek(0)
    return output
