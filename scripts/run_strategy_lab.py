from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from statistics import mean
from typing import Any

from holm.market_data import BinancePublicClient
from holm.walk_forward import metrics
from scripts.run_historical_walk_forward import (
    DEFAULT_SYMBOLS,
    INTERVAL_MS,
    fetch_funding_rates,
    fetch_klines,
)

STRATEGIES = ("ema_pullback", "donchian_breakout", "rsi_trend_reversion")


def ema(values: list[float], period: int) -> list[float]:
    alpha = 2.0 / (period + 1)
    out: list[float] = []
    current = values[0]
    for value in values:
        current = alpha * value + (1 - alpha) * current
        out.append(current)
    return out


def rsi(values: list[float], period: int = 2) -> list[float]:
    gains = [0.0] * len(values)
    losses = [0.0] * len(values)
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains[i], losses[i] = max(change, 0.0), max(-change, 0.0)
    out = [50.0] * len(values)
    avg_gain = mean(gains[1:period + 1]) if len(values) > period else 0.0
    avg_loss = mean(losses[1:period + 1]) if len(values) > period else 0.0
    if len(values) > period:
        out[period] = (
            50.0 if avg_gain == 0 and avg_loss == 0
            else 100.0 if avg_loss == 0
            else 100 - 100 / (1 + avg_gain / avg_loss)
        )
    for i in range(period + 1, len(values)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = (
            50.0 if avg_gain == 0 and avg_loss == 0
            else 100.0 if avg_loss == 0
            else 100 - 100 / (1 + avg_gain / avg_loss)
        )
    return out


def atr(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    values = [0.0] * len(candles)
    ranges = [0.0] * len(candles)
    for i in range(1, len(candles)):
        prev = float(candles[i - 1]["close"])
        ranges[i] = max(
            float(candles[i]["high"]) - float(candles[i]["low"]),
            abs(float(candles[i]["high"]) - prev),
            abs(float(candles[i]["low"]) - prev),
        )
        values[i] = mean(ranges[max(1, i - period + 1):i + 1])
    return values


def adx_series(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    """Causal rolling ADX estimate using only the current and prior OHLC bars."""
    tr = [0.0] * len(candles)
    plus_dm = [0.0] * len(candles)
    minus_dm = [0.0] * len(candles)
    for i in range(1, len(candles)):
        high_now, high_prev = float(candles[i]["high"]), float(candles[i - 1]["high"])
        low_now, low_prev = float(candles[i]["low"]), float(candles[i - 1]["low"])
        previous_close = float(candles[i - 1]["close"])
        tr[i] = max(
            high_now - low_now,
            abs(high_now - previous_close),
            abs(low_now - previous_close),
        )
        up_move, down_move = high_now - high_prev, low_prev - low_now
        if up_move > down_move and up_move > 0:
            plus_dm[i] = up_move
        elif down_move > up_move and down_move > 0:
            minus_dm[i] = down_move
    dx = [0.0] * len(candles)
    for i in range(period, len(candles)):
        start = max(1, i - period + 1)
        tr_sum = sum(tr[start:i + 1])
        if tr_sum <= 0:
            continue
        plus_di = 100 * sum(plus_dm[start:i + 1]) / tr_sum
        minus_di = 100 * sum(minus_dm[start:i + 1]) / tr_sum
        denominator = plus_di + minus_di
        if denominator > 0:
            dx[i] = 100 * abs(plus_di - minus_di) / denominator
    out = [0.0] * len(candles)
    for i in range(period * 2, len(candles)):
        window = dx[max(period, i - period + 1):i + 1]
        out[i] = mean(window) if window else 0.0
    return out


def signal_series(candles: list[dict[str, Any]], strategy: str) -> list[int]:
    """Return -1/0/+1 signals using only data available at each candle close."""
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c["volume"]) for c in candles]
    e20, e50, e200 = ema(closes, 20), ema(closes, 50), ema(closes, 200)
    r2 = rsi(closes, 2)
    out = [0] * len(candles)
    for i in range(200, len(candles) - 1):
        if strategy == "ema_pullback":
            if e20[i] > e50[i] and closes[i] > e50[i] and closes[i - 1] <= e20[i - 1] < closes[i]:
                out[i] = 1
            elif e20[i] < e50[i] and closes[i] < e50[i] and closes[i - 1] >= e20[i - 1] > closes[i]:
                out[i] = -1
        elif strategy == "donchian_breakout":
            top, bottom = max(highs[i - 20:i]), min(lows[i - 20:i])
            avg_volume = mean(volumes[i - 20:i])
            if closes[i] > top and volumes[i] > avg_volume * 1.1:
                out[i] = 1
            elif closes[i] < bottom and volumes[i] > avg_volume * 1.1:
                out[i] = -1
        elif strategy == "rsi_trend_reversion":
            if closes[i] > e200[i] and r2[i] < 5 and closes[i] < e20[i]:
                out[i] = 1
            elif closes[i] < e200[i] and r2[i] > 95 and closes[i] > e20[i]:
                out[i] = -1
        else:
            raise ValueError(f"Unknown strategy: {strategy}")
    return out


def replay(
    symbol: str, timeframe: str, candles: list[dict[str, Any]], strategy: str,
    funding: list[dict[str, Any]], *, fee_bps: float = 5.0,
    slippage_bps: float = 2.0, stop_atr: float = 1.5,
    target_r: float = 2.0, max_hold: int = 24,
) -> dict[str, Any]:
    if len(candles) < 300:
        return {"symbol": symbol, "timeframe": timeframe, "strategy": strategy,
                "trades": [], "data_status": "INSUFFICIENT_HISTORY"}
    signals = signal_series(candles, strategy)
    atr_values = atr(candles)
    closes = [float(candle["close"]) for candle in candles]
    ema200_values = ema(closes, 200)
    adx_values = adx_series(candles)
    split = int(len(candles) * 0.7)
    split_time = int(candles[split]["timestamp"])
    trades: list[dict[str, Any]] = []
    i = 200
    fee, slip = fee_bps / 10_000, slippage_bps / 10_000
    while i < len(candles) - 2:
        direction = signals[i]
        if not direction or atr_values[i] <= 0:
            i += 1
            continue
        entry_bar = candles[i + 1]
        raw_entry = float(entry_bar["open"])
        entry = raw_entry * (1 + slip * direction)
        risk = atr_values[i] * stop_atr
        stop = entry - direction * risk
        target = entry + direction * risk * target_r
        last = min(len(candles) - 1, i + 1 + max_hold - 1)
        exit_price, exit_reason, exit_index = float(candles[last]["close"]), "TIME_EXIT", last
        for j in range(i + 1, last + 1):
            bar = candles[j]
            lo, hi = float(bar["low"]), float(bar["high"])
            stop_hit = lo <= stop if direction == 1 else hi >= stop
            target_hit = hi >= target if direction == 1 else lo <= target
            if stop_hit:
                raw_exit = (
                    min(float(bar["open"]), stop)
                    if direction == 1
                    else max(float(bar["open"]), stop)
                )
                exit_price, exit_reason, exit_index = raw_exit * (1 - slip * direction), "STOP", j
                break
            if target_hit:
                exit_price, exit_reason, exit_index = target * (1 - slip * direction), "TARGET", j
                break
        if exit_reason == "TIME_EXIT":
            exit_price *= 1 - slip * direction
        gross = direction * (exit_price - entry)
        fees = (abs(entry) + abs(exit_price)) * fee
        entry_time = int(entry_bar["timestamp"])
        exit_time = int(candles[exit_index].get("close_time", candles[exit_index]["timestamp"]))
        funding_pnl = 0.0
        for item in funding:
            ft = int(item.get("fundingTime", 0))
            if entry_time < ft <= exit_time:
                rate = float(item.get("fundingRate", 0.0))
                if isfinite(rate):
                    funding_pnl -= direction * entry * rate
        net = gross - fees + funding_pnl
        trades.append({
            "symbol": symbol, "timeframe": timeframe, "strategy": strategy,
            "direction": "BUY" if direction == 1 else "SELL",
            "signal_time": int(candles[i]["timestamp"]), "entry_time": entry_time,
            "exit_time": exit_time, "exit_reason": exit_reason,
            "net_r": net / risk, "net_pnl": net, "fees": fees,
            "funding_pnl": funding_pnl, "bars_held": exit_index - i,
            "adx14": adx_values[i],
            "ema200_slope_pct": (
                (ema200_values[i] - ema200_values[i - 10])
                / ema200_values[i - 10] * 100
                if i >= 210 and ema200_values[i - 10] else 0.0
            ),
            "atr_pct": atr_values[i] / closes[i] * 100 if closes[i] else 0.0,
        })
        i = exit_index + 1
    ins = [t for t in trades if t["signal_time"] < split_time and t["exit_time"] < split_time]
    oos = [t for t in trades if t["signal_time"] >= split_time]
    return {
        "symbol": symbol, "timeframe": timeframe, "strategy": strategy,
        "candles": len(candles), "split_timestamp": split_time,
        "in_sample": metrics(ins), "out_of_sample": metrics(oos),
        "trades": trades, "data_status": "OK",
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    client = BinancePublicClient(timeout=20.0)
    start = datetime.fromisoformat(args.start).replace(tzinfo=UTC)
    end = (
        datetime.now(UTC)
        if args.end == "now"
        else datetime.fromisoformat(args.end).replace(tzinfo=UTC)
    )
    start_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    strategy_names = [args.strategy] if args.strategy else list(STRATEGIES)
    if not symbols or len(symbols) > 12 or len(set(symbols)) != len(symbols):
        raise SystemExit("Provide 1-12 unique USD-M symbols")
    if not tfs or any(t not in INTERVAL_MS for t in tfs):
        raise SystemExit("Timeframes must be selected from 15m,1h,4h,1d")
    if any(strategy not in STRATEGIES for strategy in strategy_names):
        raise SystemExit("Unknown strategy family")
    funding = {
        symbol: await fetch_funding_rates(client, symbol, start_ms, end_ms)
        for symbol in symbols
    }

    async def load(symbol: str, timeframe: str):
        return symbol, timeframe, await fetch_klines(
            client, symbol, timeframe, start_ms, end_ms
        )

    loaded = await asyncio.gather(
        *(load(symbol, timeframe) for symbol in symbols for timeframe in tfs)
    )
    results = [
        replay(
            symbol, timeframe, candles, strategy, funding[symbol],
            fee_bps=args.fee_bps, slippage_bps=args.slippage_bps,
        )
        for symbol, timeframe, candles in loaded
        for strategy in strategy_names
    ]
    summary: dict[str, Any] = {}
    for strategy in strategy_names:
        train = sorted(
            (
                trade for result in results for trade in result["trades"]
                if trade["signal_time"] < result.get("split_timestamp", 0)
                and trade["exit_time"] < result.get("split_timestamp", 0)
                and result["strategy"] == strategy
            ),
            key=lambda trade: trade["entry_time"],
        )
        test = sorted(
            (
                trade for result in results for trade in result["trades"]
                if trade["signal_time"] >= result.get("split_timestamp", 0)
                and result["strategy"] == strategy
            ),
            key=lambda trade: trade["entry_time"],
        )
        summary[strategy] = {
            "in_sample": metrics(train),
            "out_of_sample": metrics(test),
        }
    ranked = sorted(
        strategy_names,
        key=lambda name: (
            summary[name]["in_sample"]["expectancy_r"] is not None
            and summary[name]["in_sample"]["expectancy_r"] > 0
            and summary[name]["in_sample"]["profit_factor"] is not None
            and summary[name]["in_sample"]["profit_factor"] > 1,
            summary[name]["in_sample"]["expectancy_r"] or -999,
        ),
        reverse=True,
    )
    selected = ranked[0]
    selected_is = summary[selected]["in_sample"]
    selected_oos = summary[selected]["out_of_sample"]
    timeframe_oos: dict[str, Any] = {}
    for timeframe in tfs:
        trades = sorted(
            (
                trade for result in results
                if result["strategy"] == selected
                and result["timeframe"] == timeframe
                for trade in result["trades"]
                if trade["signal_time"] >= result.get("split_timestamp", 0)
            ),
            key=lambda trade: trade["entry_time"],
        )
        timeframe_oos[timeframe] = metrics(trades)
    symbol_oos: dict[str, Any] = {}
    for symbol in symbols:
        trades = sorted(
            (
                trade for result in results
                if result["strategy"] == selected and result["symbol"] == symbol
                for trade in result["trades"]
                if trade["signal_time"] >= result.get("split_timestamp", 0)
            ),
            key=lambda trade: trade["entry_time"],
        )
        symbol_oos[symbol] = metrics(trades)
    positive_timeframes = sum(
        1 for item in timeframe_oos.values()
        if item["trades"] >= 30
        and item["expectancy_r"] is not None
        and item["expectancy_r"] > 0
    )
    positive_symbols = sum(
        1 for item in symbol_oos.values()
        if item["trades"] >= 20
        and item["expectancy_r"] is not None
        and item["expectancy_r"] > 0
    )
    breadth_ok = (
        positive_timeframes >= 2 if len(tfs) >= 2
        else positive_symbols >= max(4, (len(symbols) + 1) // 2)
    )
    valid = (
        selected_is["trades"] >= 100 and selected_oos["trades"] >= 100
        and selected_is["expectancy_r"] is not None and selected_is["expectancy_r"] > 0
        and selected_oos["expectancy_r"] is not None and selected_oos["expectancy_r"] > 0
        and selected_is["profit_factor"] is not None and selected_is["profit_factor"] > 1
        and selected_oos["profit_factor"] is not None and selected_oos["profit_factor"] > 1
        and breadth_ok
    )
    report = {
        "schema_version": 2,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "SHADOW_ONLY_NO_PRODUCTION_SIDE_EFFECTS",
        "source": "Binance USD-M public klines and historical funding",
        "symbols": symbols,
        "timeframes": tfs,
        "requested_start": args.start,
        "requested_end": args.end,
        "strategies": summary,
        "selection_rule": (
            "strategy family selected by in-sample metrics only; "
            "final chronological 30% is validation, never tuning"
        ),
        "in_sample_selected_strategy": selected,
        "selected_timeframe_oos": timeframe_oos,
        "selected_symbol_oos": symbol_oos,
        "breadth": {
            "positive_timeframes": positive_timeframes,
            "positive_symbols": positive_symbols,
            "rule": (
                "at least 2 timeframes with 30+ OOS trades and positive expectancy"
                if len(tfs) >= 2
                else "at least half the symbols (minimum 4) with 20+ OOS trades "
                "and positive expectancy"
            ),
        },
        "validation": "CANDIDATE_OOS_POSITIVE" if valid else "NO_VALIDATED_EDGE",
        "execution": {
            "entry": "next candle open",
            "stop": "1.5 ATR at signal close",
            "target": "2R",
            "max_hold_bars": 24,
            "fee_bps_per_side": args.fee_bps,
            "slippage_bps_per_side": args.slippage_bps,
            "funding": "historical settlements applied while position open",
            "same_candle_stop_target": "STOP_FIRST",
        },
        "limitations": [
            "OHLCV intrabar path is unknown; stop is prioritized.",
            "No market impact, liquidation, partial-fill, or latency model.",
            "No OOS tuning; the final chronological 30% is validation only.",
            "Aggregate drawdown is trade-sequence R, not a margin/capital simulation.",
            "A positive backtest is a candidate, not proof of live profitability.",
        ],
        "results": results,
    }
    Path(args.output).write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        key: report[key] for key in (
            "in_sample_selected_strategy", "strategies",
            "selected_timeframe_oos", "selected_symbol_oos",
            "breadth", "validation",
        )
    }, indent=2))
    return report

def main() -> None:
    parser = argparse.ArgumentParser(description="Independent shadow strategy-family research")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--timeframes", default="15m,1h,4h,1d")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="now")
    parser.add_argument("--output", default="holm-strategy-lab-report.json")
    parser.add_argument("--strategy", choices=STRATEGIES, default=None)
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
