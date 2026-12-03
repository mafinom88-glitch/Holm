from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from math import isfinite
from pathlib import Path
from typing import Any

import httpx

BASE_URL = "https://data.binance.vision"
INTERVALS = ("15m", "1h", "4h", "1d")
KLINE_COLUMNS = (
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trade_count", "taker_buy_base_volume",
    "taker_buy_quote_volume", "ignore",
)
AGG_TRADE_COLUMNS = (
    "bar_open_ms", "delta", "total_volume", "vwap", "poc",
    "trade_count", "complete",
)


def _month_range(start_month: str, end_month: str) -> list[tuple[int, int]]:
    start = date.fromisoformat(f"{start_month}-01")
    end = date.fromisoformat(f"{end_month}-01")
    if start > end:
        raise ValueError("start month must not be after end month")
    result = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        result.append((year, month))
        month += 1
        if month == 13:
            year += 1
            month = 1
    return result


def _archive_paths(
    symbol: str, year: int, month: int, *, interval: str | None,
    aggregate_trades: bool,
) -> tuple[str, str]:
    month_text = f"{year}-{month:02d}"
    if aggregate_trades:
        directory = f"data/futures/um/monthly/aggTrades/{symbol}"
        filename = f"{symbol}-aggTrades-{month_text}.zip"
    else:
        if interval not in INTERVALS:
            raise ValueError(f"Unsupported research interval: {interval}")
        directory = f"data/futures/um/monthly/klines/{symbol}/{interval}"
        filename = f"{symbol}-{interval}-{month_text}.zip"
    return f"{BASE_URL}/{directory}/{filename}", f"{BASE_URL}/{directory}/{filename}.CHECKSUM"


def _read_checksum(content: bytes) -> str:
    parts = content.decode("ascii").strip().split()
    if not parts or len(parts[0]) != 64:
        raise ValueError("Invalid Binance archive checksum file")
    return parts[0].lower()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_sha256(path: Path, expected: str) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected.lower():
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    return actual


def _extract_rows(
    archive_path: Path,
    *,
    aggregate_trades: bool,
    start_ms: int,
    end_ms: int,
) -> tuple[list[list[str]], int]:
    columns = AGG_TRADE_COLUMNS if aggregate_trades else KLINE_COLUMNS
    timestamp_index = 5 if aggregate_trades else 0
    rows: list[list[str]] = []
    with zipfile.ZipFile(archive_path) as archive:
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(csv_names) != 1:
            raise ValueError("Expected exactly one CSV member in Binance archive")
        with archive.open(csv_names[0]) as binary:
            text = io.TextIOWrapper(binary, encoding="utf-8", newline="")
            reader = csv.reader(text)
            for row in reader:
                if len(row) < len(columns):
                    continue
                try:
                    timestamp = int(row[timestamp_index])
                except (TypeError, ValueError):
                    # Binance archives may include a header row.
                    continue
                if start_ms <= timestamp <= end_ms:
                    rows.append(row[:len(columns)])
    return rows, len(columns)


def _extract_aggregate_trade_bars(
    archive_path: Path, *, start_ms: int, end_ms: int
) -> list[list[str]]:
    """Stream a sorted monthly aggTrades CSV into compact 15m order-flow bars."""
    summaries: list[list[str]] = []
    with zipfile.ZipFile(archive_path) as archive:
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(csv_names) != 1:
            raise ValueError("Expected exactly one CSV member in Binance archive")
        with archive.open(csv_names[0]) as binary:
            text = io.TextIOWrapper(binary, encoding="utf-8", newline="")
            reader = csv.reader(text)
            current_bar = None
            total = delta = price_volume = 0.0
            trade_count = 0
            volume_at_price: dict[float, float] = {}

            def flush() -> None:
                if current_bar is None or total <= 0:
                    return
                vwap = price_volume / total
                poc = max(volume_at_price, key=volume_at_price.get)
                summaries.append([
                    str(current_bar), str(delta), str(total), str(vwap),
                    str(poc), str(trade_count), "true",
                ])

            for row in reader:
                if len(row) < 7:
                    continue
                try:
                    timestamp = int(row[5])
                    price = float(row[1])
                    quantity = float(row[2])
                    buyer_is_maker = row[6].strip().lower() == "true"
                except (TypeError, ValueError, OverflowError):
                    continue
                if (
                    timestamp < start_ms or timestamp > end_ms
                    or not isfinite(price) or not isfinite(quantity)
                    or price <= 0 or quantity <= 0
                ):
                    continue
                bar_open = timestamp // 900_000 * 900_000
                if current_bar is not None and bar_open != current_bar:
                    flush()
                    total = delta = price_volume = 0.0
                    trade_count = 0
                    volume_at_price = {}
                current_bar = bar_open
                total += quantity
                delta += -quantity if buyer_is_maker else quantity
                price_volume += price * quantity
                volume_at_price[price] = volume_at_price.get(price, 0.0) + quantity
                trade_count += 1
            flush()
    return summaries


def collect_dataset(
    symbols: list[str],
    start_month: str,
    end_month: str,
    output_dir: Path,
    *,
    intervals: list[str] | None = None,
    include_aggtrades: bool = True,
    client: httpx.Client | None = None,
    workers: int = 4,
) -> dict[str, Any]:
    intervals = intervals or list(INTERVALS)
    if any(interval not in INTERVALS for interval in intervals):
        raise ValueError("Unsupported interval requested")
    output_dir.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    http = client or httpx.Client(timeout=60.0, follow_redirects=True)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "market": "Binance USD-M Futures",
        "source": BASE_URL,
        "symbols": sorted({symbol.upper() for symbol in symbols}),
        "months": [f"{year}-{month:02d}" for year, month in _month_range(start_month, end_month)],
        "intervals": intervals,
        "aggregate_trades_included": include_aggtrades,
        "artifacts": [],
        "missing_archives": [],
    }
    start_date = date.fromisoformat(f"{start_month}-01")
    start_ms = int(datetime.combine(
        start_date, time.min, tzinfo=UTC
    ).timestamp() * 1000)
    end_date = date.fromisoformat(f"{end_month}-01")
    if end_date.month == 12:
        next_month = date(end_date.year + 1, 1, 1)
    else:
        next_month = date(end_date.year, end_date.month + 1, 1)
    end_ms = int(datetime.combine(
        next_month, time.min, tzinfo=UTC
    ).timestamp() * 1000) - 1

    if workers < 1 or workers > 8:
        raise ValueError("workers must be between 1 and 8")

    def collect_one_file(job: tuple[str, str | None, bool]) -> dict[str, Any]:
        symbol, interval, aggregate_trades = job
        name = (
            f"{symbol}_aggTrades_15m.csv.gz" if aggregate_trades
            else f"{symbol}_{interval}.csv.gz"
        )
        destination = output_dir / name
        if destination.exists():
            raise FileExistsError(
                f"{destination} already exists; use a clean output directory"
            )
        columns = AGG_TRADE_COLUMNS if aggregate_trades else KLINE_COLUMNS
        rows_written = 0
        first_timestamp = None
        last_timestamp = None
        file_artifacts = []
        missing = []

        with gzip.open(destination, "wt", encoding="utf-8", newline="") as compressed:
            writer = csv.writer(compressed)
            writer.writerow(columns)
            for year, month in _month_range(start_month, end_month):
                url, checksum_url = _archive_paths(
                    symbol, year, month, interval=interval,
                    aggregate_trades=aggregate_trades,
                )
                with tempfile.TemporaryDirectory() as temp_dir:
                    archive_path = Path(temp_dir) / "archive.zip"
                    with http.stream("GET", url) as response:
                        if response.status_code == 404:
                            missing.append(url)
                            continue
                        response.raise_for_status()
                        with archive_path.open("wb") as archive_file:
                            for chunk in response.iter_bytes(1024 * 1024):
                                archive_file.write(chunk)
                    checksum_response = http.get(checksum_url)
                    checksum_response.raise_for_status()
                    expected = _read_checksum(checksum_response.content)
                    archive_sha = _verify_sha256(archive_path, expected)
                    if aggregate_trades:
                        rows = _extract_aggregate_trade_bars(
                            archive_path, start_ms=start_ms, end_ms=end_ms
                        )
                    else:
                        rows, _ = _extract_rows(
                            archive_path, aggregate_trades=False,
                            start_ms=start_ms, end_ms=end_ms,
                        )
                    for row in rows:
                        timestamp = int(row[0])
                        writer.writerow(row)
                        rows_written += 1
                        first_timestamp = (
                            timestamp if first_timestamp is None
                            else min(first_timestamp, timestamp)
                        )
                        last_timestamp = (
                            timestamp if last_timestamp is None
                            else max(last_timestamp, timestamp)
                        )
                    file_artifacts.append({
                        "url": url,
                        "sha256": archive_sha,
                        "rows": len(rows),
                        "symbol": symbol,
                        "interval": interval or "aggTrades",
                        "month": f"{year}-{month:02d}",
                    })

        return {
            "file": {
                "path": name,
                "rows": rows_written,
                "first_timestamp": first_timestamp,
                "last_timestamp": last_timestamp,
                "sha256": _hash_file(destination),
            },
            "artifacts": file_artifacts,
            "missing_archives": missing,
        }

    try:
        jobs = [
            (symbol, interval, aggregate_trades)
            for symbol in manifest["symbols"]
            for interval, aggregate_trades in (
                [(value, False) for value in intervals]
                + ([(None, True)] if include_aggtrades else [])
            )
        ]
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(collect_one_file, jobs))

        manifest["files"] = sorted(
            (result["file"] for result in results),
            key=lambda item: item["path"],
        )
        manifest["artifacts"] = sorted(
            (artifact for result in results for artifact in result["artifacts"]),
            key=lambda item: (
                item["symbol"], item["interval"], item["month"]
            ),
        )
        manifest["missing_archives"] = sorted(
            url for result in results for url in result["missing_archives"]
        )
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        return manifest
    finally:
        if own_client:
            http.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download checksum-verified public Binance USD-M research data"
    )
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--start-month", required=True, help="YYYY-MM")
    parser.add_argument("--end-month", required=True, help="YYYY-MM")
    parser.add_argument("--intervals", nargs="+", default=list(INTERVALS))
    parser.add_argument("--output", type=Path, default=Path("research/data"))
    parser.add_argument("--skip-aggtrades", action="store_true")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent archive groups (1-8)")
    args = parser.parse_args()
    manifest = collect_dataset(
        args.symbols, args.start_month, args.end_month, args.output,
        intervals=args.intervals,
        include_aggtrades=not args.skip_aggtrades,
        workers=args.workers,
    )
    print(json.dumps({
        "files": len(manifest.get("files", [])),
        "artifacts": len(manifest["artifacts"]),
        "missing_archives": len(manifest["missing_archives"]),
        "output": str(args.output),
    }, indent=2))


if __name__ == "__main__":
    main()
