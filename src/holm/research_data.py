"""Historical public Binance USD-M Futures data for isolated strategy research.

This module is deliberately independent from Holm's production scanner and has
no API-key, private-endpoint, order, or execution support.
"""
from __future__ import annotations

# isort: skip_file

import csv
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from json import dumps
from io import BytesIO, TextIOWrapper
from math import isfinite
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from typing import Any

import httpx


BASE_URL = "https://fapi.binance.com"
INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000,
    "4h": 14_400_000, "6h": 21_600_000, "8h": 28_800_000,
    "12h": 43_200_000, "1d": 86_400_000,
}


class HistoricalDataError(RuntimeError):
    """Raised when historical market data is incomplete or malformed."""


@dataclass(frozen=True)
class DataManifest:
    symbol: str
    interval: str
    start_ms: int
    end_ms: int
    retrieved_at: str
    candle_count: int
    raw_page_sha256: tuple[str, ...]
    gaps: tuple[tuple[int, int], ...]


def _validate_window(symbol: str, interval: str, start_ms: int, end_ms: int) -> None:
    if not symbol or not symbol.isalnum() or not symbol.isupper():
        raise ValueError("symbol must be an uppercase Binance symbol")
    if interval not in INTERVAL_MS:
        raise ValueError(f"unsupported interval: {interval}")
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("invalid historical time window")


def _normalize_rows(rows: list[list[Any]]) -> list[dict[str, int | float]]:
    by_time: dict[int, dict[str, int | float]] = {}
    for row in rows:
        if len(row) < 6:
            raise HistoricalDataError("Kline row has fewer than six fields")
        try:
            timestamp = int(row[0])
            opened, high, low, closed, volume = map(float, row[1:6])
        except (TypeError, ValueError) as exc:
            raise HistoricalDataError("Kline row contains invalid numeric values") from exc
        values = (opened, high, low, closed, volume)
        if timestamp < 0 or any(not __import__("math").isfinite(v) for v in values):
            raise HistoricalDataError("Kline row contains non-finite values")
        if high < max(opened, closed) or low > min(opened, closed) or high < low or volume < 0:
            raise HistoricalDataError("Kline row violates OHLCV constraints")
        by_time[timestamp] = {
            "timestamp": timestamp, "open": opened, "high": high, "low": low,
            "close": closed, "volume": volume,
        }
    return [by_time[key] for key in sorted(by_time)]


def find_gaps(candles: list[dict[str, int | float]], interval_ms: int) -> list[tuple[int, int]]:
    """Return missing timestamp ranges as (first_missing, last_missing)."""
    gaps = []
    for previous, current in zip(candles, candles[1:], strict=False):
        delta = int(current["timestamp"]) - int(previous["timestamp"])
        if delta > interval_ms:
            gaps.append((int(previous["timestamp"]) + interval_ms,
                         int(current["timestamp"]) - interval_ms))
    return gaps


async def download_klines(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    *,
    cache_dir: str | Path | None = None,
    base_url: str = BASE_URL,
    client: httpx.AsyncClient | None = None,
    now_ms: int | None = None,
) -> tuple[list[dict[str, int | float]], DataManifest]:
    """Download closed candles only, paging forward with checksummed raw pages."""
    _validate_window(symbol, interval, start_ms, end_ms)
    duration = INTERVAL_MS[interval]
    current_ms = now_ms if now_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    closed_end = min(end_ms, current_ms - (current_ms % duration))
    if closed_end <= start_ms:
        raise HistoricalDataError("requested window contains no fully closed candles")

    owned_client = client is None
    http = client or httpx.AsyncClient(timeout=20.0)
    rows: list[list[Any]] = []
    checksums: list[str] = []
    cursor = start_ms
    try:
        while cursor < closed_end:
            response = await http.get(
                f"{base_url.rstrip('/')}/fapi/v1/klines",
                params={"symbol": symbol, "interval": interval, "startTime": cursor,
                        "endTime": closed_end - 1, "limit": 1500},
            )
            if response.status_code in (418, 429):
                raise HistoricalDataError(
                    f"Binance rate-limited historical download (HTTP {response.status_code})"
                )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, list):
                raise HistoricalDataError("Binance kline response is not a list")
            if not payload:
                break
            checksums.append(sha256(response.content).hexdigest())
            page = sorted(payload, key=lambda item: int(item[0]))
            fresh = [item for item in page if int(item[0]) >= cursor]
            if not fresh:
                raise HistoricalDataError("pagination made no forward progress")
            rows.extend(fresh)
            next_cursor = int(fresh[-1][0]) + duration
            if next_cursor <= cursor:
                raise HistoricalDataError("pagination cursor did not advance")
            cursor = next_cursor
            if len(payload) < 1500:
                break
    finally:
        if owned_client:
            await http.aclose()

    candles = _normalize_rows(rows)
    candles = [c for c in candles if start_ms <= int(c["timestamp"]) < closed_end
               and int(c["timestamp"]) + duration <= closed_end]
    gaps = find_gaps(candles, duration)
    manifest = DataManifest(
        symbol=symbol, interval=interval, start_ms=start_ms, end_ms=closed_end,
        retrieved_at=datetime.now(UTC).isoformat(), candle_count=len(candles),
        raw_page_sha256=tuple(checksums), gaps=tuple(gaps),
    )
    if cache_dir is not None:
        directory = Path(cache_dir)
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"{symbol}_{interval}_{start_ms}_{closed_end}"
        (directory / f"{stem}.json").write_text(
            dumps(candles, separators=(",", ":"), sort_keys=True), encoding="utf-8"
        )
        (directory / f"{stem}.manifest.json").write_text(
            dumps(asdict(manifest), indent=2), encoding="utf-8"
        )
    return candles, manifest


async def download_funding_rates(
    symbol: str,
    start_ms: int,
    end_ms: int,
    *,
    base_url: str = BASE_URL,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, int | float | str]]:
    """Download timestamped funding records; missing records are never filled with zero."""
    _validate_window(symbol, "1h", start_ms, end_ms)
    owned_client = client is None
    http = client or httpx.AsyncClient(timeout=20.0)
    records: dict[int, dict[str, int | float | str]] = {}
    cursor = start_ms
    try:
        while cursor < end_ms:
            response = await http.get(
                f"{base_url.rstrip('/')}/fapi/v1/fundingRate",
                params={"symbol": symbol, "startTime": cursor,
                        "endTime": end_ms - 1, "limit": 1000},
            )
            if response.status_code in (418, 429):
                raise HistoricalDataError(
                    f"Binance rate-limited funding download (HTTP {response.status_code})"
                )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, list):
                raise HistoricalDataError("Binance funding response is not a list")
            if not payload:
                break
            for item in payload:
                timestamp = int(item["fundingTime"])
                rate = float(item["fundingRate"])
                if not __import__("math").isfinite(rate):
                    raise HistoricalDataError("Funding rate is not finite")
                records[timestamp] = {
                    "symbol": str(item["symbol"]), "funding_time": timestamp,
                    "funding_rate": rate,
                }
            next_cursor = max(int(item["fundingTime"]) for item in payload) + 1
            if next_cursor <= cursor:
                raise HistoricalDataError("funding pagination made no forward progress")
            cursor = next_cursor
            if len(payload) < 1000:
                break
    finally:
        if owned_client:
            await http.aclose()
    return [records[key] for key in sorted(records)]


VISION_BASE_URL = "https://data.binance.vision"


async def _verified_archive_rows(
    client: httpx.AsyncClient,
    url: str,
) -> tuple[list[list[str]], str] | None:
    """Fetch a Binance Vision ZIP and verify its published SHA-256 companion."""
    response = await client.get(url)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    checksum_response = await client.get(f"{url}.CHECKSUM")
    checksum_response.raise_for_status()
    expected = checksum_response.text.strip().split()[0].lower()
    actual = sha256(response.content).hexdigest()
    if expected != actual:
        raise HistoricalDataError(f"Binance Vision checksum mismatch for {url}")
    try:
        with ZipFile(BytesIO(response.content)) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            if len(names) != 1:
                raise HistoricalDataError(f"Unexpected files in Binance Vision archive: {url}")
            with archive.open(names[0]) as raw:
                text_stream = TextIOWrapper(raw, encoding="utf-8-sig")
                rows = list(csv.reader(text_stream))
    except BadZipFile as exc:
        raise HistoricalDataError(f"Invalid Binance Vision ZIP archive: {url}") from exc
    return rows, actual


def _month_starts(start: date, end: date) -> list[date]:
    cursor = date(start.year, start.month, 1)
    last = date(end.year, end.month, 1)
    months = []
    while cursor <= last:
        months.append(cursor)
        cursor = (
            date(cursor.year + 1, 1, 1)
            if cursor.month == 12 else date(cursor.year, cursor.month + 1, 1)
        )
    return months


async def download_klines_archive(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    *,
    cache_dir: str | Path | None = None,
    base_url: str = VISION_BASE_URL,
    client: httpx.AsyncClient | None = None,
    now_ms: int | None = None,
) -> tuple[list[dict[str, int | float]], DataManifest]:
    """Load official Binance Vision USD-M monthly/daily kline archives with checksums."""
    _validate_window(symbol, interval, start_ms, end_ms)
    duration = INTERVAL_MS[interval]
    current_ms = now_ms if now_ms is not None else int(
        datetime.now(UTC).timestamp() * 1000
    )
    closed_end = min(end_ms, current_ms - (current_ms % duration))
    if closed_end <= start_ms:
        raise HistoricalDataError("requested window contains no fully closed candles")
    start_date = datetime.fromtimestamp(start_ms / 1000, UTC).date()
    end_date = min(
        datetime.fromtimestamp((closed_end - 1) / 1000, UTC).date(),
        datetime.fromtimestamp(current_ms / 1000, UTC).date() - timedelta(days=1),
    )
    if end_date < start_date:
        raise HistoricalDataError("no complete Binance Vision daily archive in requested range")

    owned_client = client is None
    http = client or httpx.AsyncClient(timeout=45.0)
    rows: list[list[str]] = []
    checksums: list[str] = []
    try:
        today = datetime.fromtimestamp(current_ms / 1000, UTC).date()
        previous_month = (date(today.year, today.month, 1) - timedelta(days=1))
        daily_cutoff = date(previous_month.year, previous_month.month, 1)
        for month in _month_starts(start_date, end_date):
            month_end = (
                date(month.year + 1, 1, 1) - timedelta(days=1)
                if month.month == 12
                else date(month.year, month.month + 1, 1) - timedelta(days=1)
            )
            monthly_url = (
                f"{base_url.rstrip('/')}/data/futures/um/monthly/klines/"
                f"{symbol}/{interval}/{symbol}-{interval}-{month:%Y-%m}.zip"
            )
            monthly_result = None
            if month < daily_cutoff:
                monthly_result = await _verified_archive_rows(http, monthly_url)
            if monthly_result is not None:
                month_rows, checksum = monthly_result
                checksums.append(checksum)
                rows.extend(
                    row for row in month_rows
                    if row and row[0].strip().isdigit()
                )
                continue

            first_day = max(start_date, month)
            last_day = min(end_date, month_end)
            day = first_day
            while day <= last_day:
                daily_url = (
                    f"{base_url.rstrip('/')}/data/futures/um/daily/klines/"
                    f"{symbol}/{interval}/{symbol}-{interval}-{day:%Y-%m-%d}.zip"
                )
                daily_result = await _verified_archive_rows(http, daily_url)
                if daily_result is not None:
                    day_rows, checksum = daily_result
                    checksums.append(checksum)
                    rows.extend(
                        row for row in day_rows
                        if row and row[0].strip().isdigit()
                    )
                day += timedelta(days=1)
    finally:
        if owned_client:
            await http.aclose()

    if not rows:
        raise HistoricalDataError("Binance Vision returned no USD-M Futures klines")
    candles = _normalize_rows(rows)
    candles = [
        candle for candle in candles
        if start_ms <= int(candle["timestamp"]) < closed_end
        and int(candle["timestamp"]) + duration <= closed_end
    ]
    if not candles:
        raise HistoricalDataError("no closed candles remained after archive filtering")
    gaps = find_gaps(candles, duration)
    manifest = DataManifest(
        symbol=symbol, interval=interval, start_ms=start_ms, end_ms=closed_end,
        retrieved_at=datetime.now(UTC).isoformat(), candle_count=len(candles),
        raw_page_sha256=tuple(checksums), gaps=tuple(gaps),
    )
    if cache_dir is not None:
        directory = Path(cache_dir)
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"{symbol}_{interval}_{start_ms}_{closed_end}"
        (directory / f"{stem}.json").write_text(
            dumps(candles, separators=(",", ":"), sort_keys=True), encoding="utf-8"
        )
        (directory / f"{stem}.manifest.json").write_text(
            dumps(asdict(manifest), indent=2), encoding="utf-8"
        )
    return candles, manifest


async def download_funding_rates_archive(
    symbol: str,
    start_ms: int,
    end_ms: int,
    *,
    base_url: str = VISION_BASE_URL,
    client: httpx.AsyncClient | None = None,
    now_ms: int | None = None,
) -> list[dict[str, int | float | str]]:
    """Load completed-month USD-M funding archives; incomplete months are never zero-filled."""
    _validate_window(symbol, "1h", start_ms, end_ms)
    current_ms = now_ms if now_ms is not None else int(
        datetime.now(UTC).timestamp() * 1000
    )
    current_month_start = date(
        datetime.fromtimestamp(current_ms / 1000, UTC).year,
        datetime.fromtimestamp(current_ms / 1000, UTC).month,
        1,
    )
    current_month_ms = int(datetime(
        current_month_start.year, current_month_start.month, 1, tzinfo=UTC
    ).timestamp() * 1000)
    if end_ms > current_month_ms:
        raise HistoricalDataError(
            "Binance Vision funding archives cover completed months only; "
            "requested end reaches an unpublished month"
        )
    start_date = datetime.fromtimestamp(start_ms / 1000, UTC).date()
    end_date = datetime.fromtimestamp((end_ms - 1) / 1000, UTC).date()
    owned_client = client is None
    http = client or httpx.AsyncClient(timeout=45.0)
    records: dict[int, dict[str, int | float | str]] = {}
    try:
        for month in _month_starts(start_date, end_date):
            url = (
                f"{base_url.rstrip('/')}/data/futures/um/monthly/fundingRate/"
                f"{symbol}/{symbol}-fundingRate-{month:%Y-%m}.zip"
            )
            result = await _verified_archive_rows(http, url)
            if result is None:
                raise HistoricalDataError(
                    f"Missing official Binance Vision funding archive: {month:%Y-%m}"
                )
            rows, checksum = result
            if not rows:
                raise HistoricalDataError(f"Empty funding archive for {month:%Y-%m}")
            header = [name.strip().lower() for name in rows[0]]
            required = {"calc_time", "last_funding_rate"}
            if not required.issubset(header):
                raise HistoricalDataError(
                    f"Unexpected funding CSV schema for {month:%Y-%m}: {header}"
                )
            for row in rows[1:]:
                if len(row) < len(header):
                    raise HistoricalDataError("Funding archive row has missing columns")
                item = dict(zip(header, row, strict=True))
                timestamp = int(item["calc_time"])
                rate = float(item["last_funding_rate"])
                if not isfinite(rate):
                    raise HistoricalDataError("Funding archive contains non-finite rate")
                if start_ms <= timestamp < end_ms:
                    records[timestamp] = {
                        "symbol": symbol, "funding_time": timestamp, "funding_rate": rate,
                        "source_sha256": checksum,
                    }
    finally:
        if owned_client:
            await http.aclose()
    if not records:
        raise HistoricalDataError("No timestamped funding records found in requested range")
    return [records[key] for key in sorted(records)]
