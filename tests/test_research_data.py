from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

_script_path = Path(__file__).resolve().parents[1] / "scripts" / "collect_research_data.py"
_spec = importlib.util.spec_from_file_location("collect_research_data", _script_path)
assert _spec is not None and _spec.loader is not None
_collector = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _collector
_spec.loader.exec_module(_collector)
_archive_paths = _collector._archive_paths
_extract_rows = _collector._extract_rows
_month_range = _collector._month_range
collect_dataset = _collector.collect_dataset


class _Response:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_bytes(self, chunk_size: int):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class _FakeHttp:
    def __init__(self, archives):
        self.archives = archives

    def stream(self, method, url):
        return _Response(self.archives[url])

    def get(self, url):
        filename = url.rsplit("/", 1)[-1].removesuffix(".CHECKSUM")
        archive_url = url.removesuffix(".CHECKSUM")
        digest = hashlib.sha256(self.archives[archive_url]).hexdigest()
        return _Response(f"{digest}  {filename}".encode("ascii"))


def _zip_csv(row):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        csv_buffer = io.StringIO()
        csv.writer(csv_buffer).writerow(row)
        archive.writestr("sample.csv", csv_buffer.getvalue())
    return buffer.getvalue()


def test_month_range_and_usdm_archive_paths_are_deterministic():
    assert _month_range("2026-11", "2027-01") == [
        (2026, 11), (2026, 12), (2027, 1),
    ]
    kline_url, _ = _archive_paths(
        "BTCUSDT", 2026, 11, interval="15m", aggregate_trades=False,
    )
    trades_url, _ = _archive_paths(
        "BTCUSDT", 2026, 11, interval=None, aggregate_trades=True,
    )
    assert "/futures/um/monthly/klines/BTCUSDT/15m/" in kline_url
    assert "/futures/um/monthly/aggTrades/BTCUSDT/" in trades_url


def test_extract_rows_keeps_only_requested_timestamp_range(tmp_path):
    archive_path = tmp_path / "sample.zip"
    archive_path.write_bytes(_zip_csv([
        1767225600000, "100", "101", "99", "100.5", "20",
        1767226499999, "2000", "5", "10", "8", "4",
    ]))
    rows, columns = _extract_rows(
        archive_path, aggregate_trades=False,
        start_ms=1767225600000, end_ms=1767225600000,
    )
    assert columns == 12
    assert len(rows) == 1
    assert rows[0][1] == "100"


def test_collector_verifies_checksum_and_writes_research_manifest(tmp_path):
    symbol = "BTCUSDT"
    kline_url, _ = _archive_paths(
        symbol, 2026, 1, interval="15m", aggregate_trades=False,
    )
    trade_url, _ = _archive_paths(
        symbol, 2026, 1, interval=None, aggregate_trades=True,
    )
    kline_zip = _zip_csv([
        1767225600000, "100", "101", "99", "100.5", "20",
        1767226499999, "2000", "5", "10", "8", "0",
    ])
    trade_zip = _zip_csv([
        "1", "100", "2", "1", "1",
        int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000),
        "false",
    ])
    fake = _FakeHttp({kline_url: kline_zip, trade_url: trade_zip})

    manifest = collect_dataset(
        [symbol], "2026-01", "2026-01", tmp_path,
        intervals=["15m"], include_aggtrades=True, client=fake, workers=2,
    )

    assert len(manifest["artifacts"]) == 2
    assert manifest["missing_archives"] == []
    assert {item["rows"] for item in manifest["files"]} == {1}
    assert (tmp_path / "manifest.json").exists()
    assert (tmp_path / "BTCUSDT_15m.csv.gz").exists()
    assert (tmp_path / "BTCUSDT_aggTrades_15m.csv.gz").exists()


def test_collector_rejects_worker_counts_outside_supported_range(tmp_path):
    try:
        collect_dataset(
            ["BTCUSDT"], "2026-01", "2026-01", tmp_path,
            intervals=["15m"], client=_FakeHttp({}), workers=0,
        )
    except ValueError as exc:
        assert "workers must be between 1 and 8" in str(exc)
    else:
        raise AssertionError("invalid worker count should be rejected")
