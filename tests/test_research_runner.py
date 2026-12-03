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
\n