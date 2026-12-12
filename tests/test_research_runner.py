from __future__ import annotations

import csv
import gzip
import importlib.util
import sys
from pathlib import Path

_script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_abcs_research.py"
_spec = importlib.util.spec_from_file_location("run_abcs_research", _script_path)
assert _spec is not None and _spec.loader is not None
_runner = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _runner
_spec.loader.exec_module(_runner)


def _write_klines(path: Path, interval_ms: int, count: int = 100):
    fields = [
        "open_time", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trade_count",
        "taker_buy_base_volume", "taker_buy_quote_volume", "ignore",
    ]
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(fields)
        for index in range(count):
            start = index * interval_ms
            writer.writerow([
                start, "100", "100.5", "99.5", "100", "100",
                start + interval_ms - 1, "1000000", "100",
                "50", "500000", "0",
            ])


def test_abcs_runner_accepts_same_snapshot_dataset_and_emits_empty_sample_report(tmp_path):
    symbol = "ALTUSDT"
    intervals = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
    for timeframe, interval_ms in intervals.items():
        _write_klines(tmp_path / f"{symbol}_{timeframe}.csv.gz", interval_ms)
    report = _runner.run_replay(
        tmp_path,
        min_quality_score=75,
        fee_bps_per_side=5,
        slippage_bps_per_side=3,
        risk_per_trade_pct=1,
    )
    assert report["experiment"].startswith("A=current baseline")
    assert report["trade_count"] == 0
    assert report["primary_metrics"] == {}
    assert report["coverage"]["symbols"][symbol]["15m"]["candles"] == 100
    assert set(report["cost_sensitivity"]) == {"low_cost", "base", "stress"}
    assert set(report["chronological_splits"]) == {
        "train", "validation", "out_of_sample",
    }


def test_variant_d_abstains_only_in_high_volatility_and_keeps_b_unchanged():
    from types import SimpleNamespace

    bull = SimpleNamespace(regime="bull")
    high_vol = SimpleNamespace(regime="high_volatility")
    signals = {"A": object(), "B": bull, "C": object()}
    replay = _runner._replay_variant_signals(signals)

    assert replay["B"] is bull
    assert replay["D"] is bull
    assert _runner._replay_variant_allowed("B", high_vol)
    assert not _runner._replay_variant_allowed("D", high_vol)
    assert _runner._replay_variant_allowed("D", bull)


def test_load_klines_accepts_headerless_binance_positional_csv(tmp_path):
    path = tmp_path / "headerless.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            0, "100", "101", "99", "100.5", "12",
            899999, "1200", "8", "6", "600", "0",
        ])
    rows = _runner._load_klines(path)
    assert len(rows) == 1
    assert rows[0]["timestamp"] == 0
    assert rows[0]["close_time"] == 899999
    assert rows[0]["quote_volume"] == 1200.0


def test_load_klines_accepts_utf8_bom_and_whitespace_in_header(tmp_path):
    path = tmp_path / "bom.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            " open_time ", "open", "high", "low", "close", "volume",
            "close_time", "quote_volume",
        ])
        writer.writerow([0, "100", "101", "99", "100.5", "12", 899999, "1200"])
    rows = _runner._load_klines(path)
    assert len(rows) == 1
    assert rows[0]["timestamp"] == 0
    assert rows[0]["quote_volume"] == 1200.0


def test_dataset_symbol_discovery_excludes_aggregated_trade_sidecars(tmp_path):
    (tmp_path / "BTCUSDT_15m.csv.gz").touch()
    (tmp_path / "BTCUSDT_aggTrades_15m.csv.gz").touch()
    (tmp_path / "ETHUSDT_15m.csv.gz").touch()
    assert _runner._dataset_symbols(tmp_path) == ["BTCUSDT", "ETHUSDT"]




def test_order_flow_coverage_reports_missing_intervals_and_trade_counts():
    candles = {
        "BTCUSDT": {
            "15m": [
                {"timestamp": index * 900_000, "close_time": index * 900_000 + 899_999}
                for index in range(4)
            ]
        }
    }
    flows = {
        "BTCUSDT": {
            0: {"trade_count": 10},
            1_800_000: {"trade_count": 7},
        }
    }
    report = _runner._coverage(candles, [], flows)
    flow = report["order_flow"]["BTCUSDT"]
    assert flow["trade_active_15m_bars"] == 2
    assert flow["kline_15m_intervals_in_span"] == 4
    assert flow["intervals_without_recorded_trades"] == 2
    assert flow["gaps_between_trade_active_bars"] == 1
    assert flow["trade_activity_pct_of_kline_span"] == 50.0
    assert flow["total_aggregate_trades"] == 17
    assert "not data completeness" in flow["interpretation"]


def test_chronological_boundaries_use_dataset_calendar_span():
    candles = {
        "BTCUSDT": {
            "15m": [{"timestamp": index * 100} for index in range(11)],
        },
    }
    assert _runner._chronological_boundaries(candles) == (0, 600, 800, 1000)


def test_chronological_trade_splits_share_fixed_calendar_cutoffs():
    from types import SimpleNamespace

    trades = [
        SimpleNamespace(signal_timestamp_ms=100),
        SimpleNamespace(signal_timestamp_ms=600),
        SimpleNamespace(signal_timestamp_ms=601),
        SimpleNamespace(signal_timestamp_ms=800),
        SimpleNamespace(signal_timestamp_ms=801),
    ]
    split = _runner._chronological_trade_splits(trades, 600, 800)
    assert [trade.signal_timestamp_ms for trade in split["train"]] == [100, 600]
    assert [trade.signal_timestamp_ms for trade in split["validation"]] == [601, 800]
    assert [trade.signal_timestamp_ms for trade in split["out_of_sample"]] == [801]


def test_next_bar_open_uses_first_price_after_closed_signal_candle():
    candles = [
        {"open": 100.0, "close": 105.0},
        {"open": 103.0, "close": 108.0},
    ]
    assert _runner._next_bar_open(candles, 0) == 103.0


def test_next_bar_open_rejects_missing_following_candle():
    import pytest

    with pytest.raises(IndexError, match="following candle"):
        _runner._next_bar_open([{"open": 100.0, "close": 105.0}], 0)

def test_split_diagnostics_and_quality_threshold_sensitivity_are_time_separated():
    from holm.research import SimulatedTrade

    rows = [
        SimulatedTrade(
            variant="B", symbol="BTCUSDT", timeframe="1h",
            signal_timestamp_ms=100, regime="range", scanner="major_liquidity",
            outcome="WIN", net_r=2.0, net_bps=150.0, bars_held=3,
            false_positive=False, quality_score=88, readiness_score=100,
            plan_risk_reward=2.0,
        ),
        SimulatedTrade(
            variant="B", symbol="ETHUSDT", timeframe="15m",
            signal_timestamp_ms=200, regime="high_volatility", scanner="discovery_01",
            outcome="LOSS", net_r=-1.0, net_bps=-80.0, bars_held=2,
            false_positive=True, quality_score=80, readiness_score=100,
            plan_risk_reward=1.8,
        ),
        SimulatedTrade(
            variant="B", symbol="SOLUSDT", timeframe="1h",
            signal_timestamp_ms=300, regime="bull", scanner="discovery_02",
            outcome="WIN", net_r=1.5, net_bps=120.0, bars_held=4,
            false_positive=False, quality_score=90, readiness_score=100,
            plan_risk_reward=2.2,
        ),
    ]

    diagnostics = _runner._chronological_segment_diagnostics(
        rows, train_end_ms=150, validation_end_ms=250, risk_per_trade_pct=1.0,
    )
    assert diagnostics["splits"]["train"]["overall"]["B"]["closed"] == 1
    assert diagnostics["splits"]["validation"]["timeframe"]["15m"]["B"]["losses"] == 1
    assert diagnostics["splits"]["out_of_sample"]["regime"]["bull"]["B"]["wins"] == 1

    sensitivity = _runner._quality_threshold_sensitivity(
        rows, train_end_ms=150, validation_end_ms=250,
        risk_per_trade_pct=1.0, thresholds=(75, 85),
    )
    assert sensitivity["splits"]["train"]["85"]["B"]["closed"] == 1
    assert sensitivity["splits"]["validation"]["85"] == {}
    assert sensitivity["splits"]["out_of_sample"]["85"]["B"]["closed"] == 1
    assert "not a win probability" in sensitivity["interpretation"]

