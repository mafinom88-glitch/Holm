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

STRATEGIES = (
    "ema_pullback",
    "donchian_breakout",
    "rsi_trend_reversion",
    "rsi_trend_reversion_adx15",
    "rsi_trend_reversion_adx20",
    "rsi_trend_reversion_adx25",
    "rsi_trend_reversion_adx30",
    "donchian_breakout_adx20",
    "donchian_breakout_adx25",
    "donchian_breakout_trend",
    "donchian_breakout_regime",
)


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


def adx(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    """Causal ADX approximation using only the current and prior closed candles."""
    n = len(candles)
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = float(candles[i]["high"]) - float(candles[i - 1]["high"])
        down = float(candles[i - 1]["low"]) - float(candles[i]["low"])
        plus_dm[i] = max(up, 0.0) if up > down else 0.0
        minus_dm[i] = max(down, 0.0) if down > up else 0.0
        prev_close = float(candles[i - 1]["close"])
        tr[i] = max(
            float(candles[i]["high"]) - float(candles[i]["low"]),
            abs(float(candles[i]["high"]) - prev_close),
            abs(float(candles[i]["low"]) - prev_close),
        )
    out = [0.0] * n
    dx = [0.0] * n
    for i in range(period, n):
        start = max(1, i - period + 1)
        tr_sum = sum(tr[start:i + 1])
        if tr_sum <= 0:
            continue
        pdi = 100.0 * sum(plus_dm[start:i + 1]) / tr_sum
        mdi = 100.0 * sum(minus_dm[start:i + 1]) / tr_sum
        denom = pdi + mdi
        dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0
        left = max(period, i - period + 1)
        out[i] = mean(dx[left:i + 1])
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
    adx_threshold = None
    if strategy.startswith("rsi_trend_reversion_adx"):
        adx_threshold = float(strategy.removeprefix("rsi_trend_reversion_adx"))
    needs_adx = adx_threshold is not None or strategy in {
        "donchian_breakout_adx20", "donchian_breakout_adx25", "donchian_breakout_regime"
    }
    adx_values = adx(candles) if needs_adx else [0.0] * len(candles)
    for i in range(200, len(candles) - 1):
        if strategy == "ema_pullback":
            if e20[i] > e50[i] and closes[i] > e50[i] and closes[i - 1] <= e20[i - 1] < closes[i]:
                out[i] = 1
            elif e20[i] < e50[i] and closes[i] < e50[i] and closes[i - 1] >= e20[i - 1] > closes[i]:
                out[i] = -1
        elif strategy.startswith("donchian_breakout"):
            top, bottom = max(highs[i - 20:i]), min(lows[i - 20:i])
            avg_volume = mean(volumes[i - 20:i])
            direction = 0
            if closes[i] > top and volumes[i] > avg_volume * 1.1:
                direction = 1
            elif closes[i] < bottom and volumes[i] > avg_volume * 1.1:
                direction = -1
            if not direction:
                continue
            # Predeclared causal regime gates; all use the signal candle close only.
            if strategy.endswith("_adx20") and adx_values[i] < 20:
                continue
            if strategy.endswith("_adx25") and adx_values[i] < 25:
                continue
            trend_up = closes[i] > e200[i] and e200[i] > e200[i - 20]
            trend_down = closes[i] < e200[i] and e200[i] < e200[i - 20]
            if strategy.endswith("_trend") and not (
                (direction == 1 and trend_up) or (direction == -1 and trend_down)
            ):
                continue
            if strategy.endswith("_regime") and (
                adx_values[i] < 20 or not (
                    (direction == 1 and trend_up) or (direction == -1 and trend_down)
                )
            ):
                continue
            out[i] = direction
        elif strategy == "rsi_trend_reversion" or adx_threshold is not None:
            if adx_threshold is not None and adx_values[i] < adx_threshold:
                continue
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
    split_index: int | None = None,
) -> dict[str, Any]:
    if len(candles) < 300:
        return {"symbol": symbol, "timeframe": timeframe, "strategy": strategy,
                "trades": [], "data_status": "INSUFFICIENT_HISTORY"}
    signals = signal_series(candles, strategy)
    atr_values = atr(candles)
    split = int(len(candles) * 0.7) if split_index is None else split_index
    split = max(201, min(split, len(candles) - 2))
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
    if not symbols or len(symbols) > 12 or len(set(symbols)) != len(symbols):
        raise SystemExit("Provide 1-12 unique USD-M symbols")
    if not tfs or any(t not in INTERVAL_MS for t in tfs):
        raise SystemExit("Timeframes must be selected from 15m,1h,4h,1d")
    funding = {s: await fetch_funding_rates(client, s, start_ms, end_ms) for s in symbols}
    async def load(s: str, tf: str):
        return s, tf, await fetch_klines(client, s, tf, start_ms, end_ms)
    loaded = await asyncio.gather(*(load(s, tf) for s in symbols for tf in tfs))
    results = [
        replay(s, tf, candles, strategy, funding[s], fee_bps=args.fee_bps,
               slippage_bps=args.slippage_bps)
        for s, tf, candles in loaded for strategy in STRATEGIES
    ]
    # Expanding-window walk-forward: choose a family on prior data only,
    # then evaluate it on the immediately following, non-overlapping time slice.
    rolling_folds = []
    for fold_number, (train_fraction, test_fraction) in enumerate(
        ((0.50, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.90), (0.90, 1.00)),
        start=1,
    ):
        fold_results: dict[str, list[dict[str, Any]]] = {
            strategy: [] for strategy in STRATEGIES
        }
        for symbol, timeframe, candles in loaded:
            if len(candles) < 500:
                continue
            train_end = int(len(candles) * train_fraction)
            test_end = min(len(candles), int(len(candles) * test_fraction))
            if test_end - train_end < 50 or train_end < 300:
                continue
            fold_candles = candles[:test_end]
            for strategy in STRATEGIES:
                fold_results[strategy].append(
                    replay(
                        symbol, timeframe, fold_candles, strategy, funding[symbol],
                        fee_bps=args.fee_bps, slippage_bps=args.slippage_bps,
                        split_index=train_end,
                    )
                )
        fold_train_metrics = {}
        fold_test_metrics = {}
        for strategy, items in fold_results.items():
            train_trades = [
                trade for item in items for trade in item["trades"]
                if trade["signal_time"] < item["split_timestamp"]
                and trade["exit_time"] < item["split_timestamp"]
            ]
            test_trades = [
                trade for item in items for trade in item["trades"]
                if trade["signal_time"] >= item["split_timestamp"]
            ]
            fold_train_metrics[strategy] = metrics(train_trades)
            fold_test_metrics[strategy] = metrics(test_trades)
        fold_ranked = sorted(
            STRATEGIES,
            key=lambda name: (
                fold_train_metrics[name]["expectancy_r"] is not None
                and fold_train_metrics[name]["expectancy_r"] > 0
                and fold_train_metrics[name]["profit_factor"] is not None
                and fold_train_metrics[name]["profit_factor"] > 1,
                fold_train_metrics[name]["expectancy_r"] or -999,
            ),
            reverse=True,
        )
        chosen = fold_ranked[0]
        rolling_folds.append({
            "fold": fold_number,
            "training_fraction_end": train_fraction,
            "test_fraction_end": test_fraction,
            "selected_on_training_only": chosen,
            "selected_training_metrics": fold_train_metrics[chosen],
            "selected_test_metrics": fold_test_metrics[chosen],
            "all_test_metrics": fold_test_metrics,
        })
    rolling_positive = sum(
        1 for fold in rolling_folds
        if fold["selected_test_metrics"]["trades"] >= 30
        and fold["selected_test_metrics"]["expectancy_r"] is not None
        and fold["selected_test_metrics"]["expectancy_r"] > 0
        and fold["selected_test_metrics"]["profit_factor"] is not None
        and fold["selected_test_metrics"]["profit_factor"] > 1
    )
    rolling_walk_forward = {
        "method": "five expanding-window folds; select family on each prior window only",
        "folds": rolling_folds,
        "positive_folds": rolling_positive,
        "fold_count": len(rolling_folds),
        "validation": (
            "ROLLING_EDGE_CANDIDATE"
            if len(rolling_folds) >= 4 and rolling_positive >= 4
            else "NO_ROBUST_ROLLING_EDGE"
        ),
    }
    summary: dict[str, Any] = {}
    for strategy in STRATEGIES:
        train = sorted(
            (t for r in results for t in r["trades"]
             if t["signal_time"] < r.get("split_timestamp", 0)
             and t["exit_time"] < r.get("split_timestamp", 0)
             and r["strategy"] == strategy),
            key=lambda trade: trade["entry_time"],
        )
        test = sorted(
            (t for r in results for t in r["trades"]
             if t["signal_time"] >= r.get("split_timestamp", 0)
             and r["strategy"] == strategy),
            key=lambda trade: trade["entry_time"],
        )
        summary[strategy] = {"in_sample": metrics(train), "out_of_sample": metrics(test)}
    ranked = sorted(
        STRATEGIES,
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
    timeframe_oos = {}
    for tf in tfs:
        trades = sorted(
            (t for r in results if r["strategy"] == selected and r["timeframe"] == tf
             for t in r["trades"] if t["signal_time"] >= r.get("split_timestamp", 0)),
            key=lambda trade: trade["entry_time"],
        )
        timeframe_oos[tf] = metrics(trades)
    valid = (
        selected_is["trades"] >= 100 and selected_oos["trades"] >= 100
        and selected_is["expectancy_r"] is not None and selected_is["expectancy_r"] > 0
        and selected_oos["expectancy_r"] is not None and selected_oos["expectancy_r"] > 0
        and selected_is["profit_factor"] is not None and selected_is["profit_factor"] > 1
        and selected_oos["profit_factor"] is not None and selected_oos["profit_factor"] > 1
        and sum(
            1 for item in timeframe_oos.values()
            if item["trades"] >= 30
            and item["expectancy_r"] is not None
            and item["expectancy_r"] > 0
        ) >= 2
    )
    report = {
        "schema_version": 1, "generated_at": datetime.now(UTC).isoformat(),
        "mode": "SHADOW_ONLY_NO_PRODUCTION_SIDE_EFFECTS",
        "source": "Binance USD-M public klines and historical funding",
        "symbols": symbols, "timeframes": tfs, "requested_start": args.start,
        "requested_end": args.end, "strategies": summary,
        "selection_rule": (
            "choose family by in-sample expectancy only; "
            "evaluate once on untouched final 30%"
        ),
        "in_sample_selected_strategy": selected, "selected_timeframe_oos": timeframe_oos,
        "validation": "CANDIDATE_OOS_POSITIVE" if valid else "NO_VALIDATED_EDGE",
        "execution": {"entry": "next candle open", "stop": "1.5 ATR at signal close",
                      "target": "2R", "max_hold_bars": 24, "fee_bps_per_side": args.fee_bps,
                      "slippage_bps_per_side": args.slippage_bps,
                      "funding": "historical settlements applied while position open",
                      "same_candle_stop_target": "STOP_FIRST"},
        "limitations": ["OHLCV intrabar path is unknown; stop is prioritized.",
                        "No market impact, liquidation, partial-fill, or latency model.",
                        "IS selects one predeclared strategy family; OOS is not used for tuning.",
                        "A positive backtest is a candidate, not proof of live profitability."],
        "results": results,
        "rolling_walk_forward": rolling_walk_forward,
    }
    # Re-run the IS-selected family under deliberately harsher execution costs.
    report["cost_sensitivity"] = {}
    for label, fee_bps, slippage_bps in (
        ("moderate_stress", args.fee_bps + 3.0, args.slippage_bps + 2.0),
        ("severe_stress", args.fee_bps + 5.0, args.slippage_bps + 4.0),
    ):
        stressed = [
            replay(s, tf, candles, selected, funding[s], fee_bps=fee_bps,
                   slippage_bps=slippage_bps)
            for s, tf, candles in loaded
        ]
        stress_trades = [
            t for r in stressed for t in r["trades"]
            if t["signal_time"] >= r.get("split_timestamp", 0)
        ]
        report["cost_sensitivity"][label] = {
            "fee_bps_per_side": fee_bps,
            "slippage_bps_per_side": slippage_bps,
            "out_of_sample": metrics(stress_trades),
        }
    Path(args.output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in (
        "in_sample_selected_strategy", "strategies", "selected_timeframe_oos", "validation"
    )}, indent=2))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent shadow strategy-family research")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS))
    parser.add_argument("--timeframes", default="15m,1h,4h,1d")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="now")
    parser.add_argument("--output", default="holm-strategy-lab-report.json")
    parser.add_argument("--fee-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    args = parser.parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
