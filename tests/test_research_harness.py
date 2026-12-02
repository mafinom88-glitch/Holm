from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest

from holm.research_backtest import (
    STRATEGIES,
    BacktestConfig,
    run_backtest,
    walk_forward_backtests,
)
from holm.research_data import (
    download_funding_rates,
    download_funding_rates_archive,
    download_klines,
    download_klines_archive,
    find_gaps,
)


def candles(count: int = 56) -> list[dict[str, int | float]]:
    result = []
    for i in range(count):
        opened = 100.0
        closed = 100.0
        high, low = 101.0, 99.0
        if i == 50:
            closed, high = 103.0, 104.0
        result.append({
            "timestamp": i * 60_000, "open": opened, "high": high,
            "low": low, "close": closed, "volume": 10.0,
        })
    return result


def test_backtest_enters_only_on_bar_after_signal():
    report = run_backtest(
        candles(), "breakout", funding_rates=[],
        config=BacktestConfig(max_holding_bars=2),
    )
    assert report.signals >= 1
    assert report.trades
    assert report.trades[0].signal_time == 50 * 60_000
    assert report.trades[0].entry_time == 51 * 60_000


def test_same_bar_stop_and_target_is_ambiguous_not_win_or_loss():
    data = candles()
    data[51]["high"] = 120.0
    data[51]["low"] = 90.0
    report = run_backtest(data, "breakout", funding_rates=[])
    assert report.ambiguous == 1
    assert report.filled == 0


def test_funding_cost_is_timestamp_joined_and_not_assumed_zero():
    report = run_backtest(
        candles(), "breakout",
        config=BacktestConfig(max_holding_bars=2),
        funding_rates=[{"funding_time": 52 * 60_000, "funding_rate": 0.001}],
    )
    assert report.trades
    assert report.trades[0].funding_r > 0


def test_invalid_candles_are_rejected():
    data = candles()
    data[10]["high"] = 1.0
    with pytest.raises(ValueError, match="invalid OHLCV"):
        run_backtest(data, "breakout", funding_rates=[])


def test_gaps_are_reported_not_silently_filled():
    data = [
        {"timestamp": 0, "open": 1, "high": 2, "low": 0.5, "close": 1, "volume": 1},
        {"timestamp": 120_000, "open": 1, "high": 2, "low": 0.5, "close": 1, "volume": 1},
    ]
    assert find_gaps(data, 60_000) == [(60_000, 60_000)]


@pytest.mark.asyncio
async def test_download_klines_paginates_closed_candles_and_checksums():
    rows = [
        [0, "1", "2", "0.5", "1.5", "10"],
        [3_600_000, "1.5", "2", "1", "1.8", "11"],
        [7_200_000, "1.8", "2.2", "1.7", "2", "12"],
        [10_800_000, "2", "2.4", "1.9", "2.2", "13"],
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fapi/v1/klines"
        return httpx.Response(200, json=rows[:3])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result, manifest = await download_klines(
            "BTCUSDT", "1h", 0, 10_800_000, client=client, now_ms=10_800_000,
        )
    finally:
        await client.aclose()
    assert [item["timestamp"] for item in result] == [0, 3_600_000, 7_200_000]
    assert manifest.candle_count == 3
    assert len(manifest.raw_page_sha256) == 1


@pytest.mark.asyncio
async def test_funding_history_keeps_actual_timestamps():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/fapi/v1/fundingRate"
        return httpx.Response(200, json=[
            {"symbol": "BTCUSDT", "fundingTime": 8, "fundingRate": "0.0001"},
            {"symbol": "BTCUSDT", "fundingTime": 16, "fundingRate": "-0.0002"},
        ])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        records = await download_funding_rates(
            "BTCUSDT", 0, 20, client=client,
        )
    finally:
        await client.aclose()
    assert [item["funding_time"] for item in records] == [8, 16]
    assert records[1]["funding_rate"] == -0.0002


def test_walk_forward_windows_only_count_out_of_sample_signals():
    data = candles(70)
    reports = walk_forward_backtests(
        data, "breakout", [(50, 60), (60, 70)],
        config=BacktestConfig(max_holding_bars=2), funding_rates=[],
    )
    assert len(reports) == 2
    assert all(
        50 * 60_000 <= trade.signal_time < 60 * 60_000
        for trade in reports[0].trades
    )
    assert all(
        60 * 60_000 <= trade.signal_time < 69 * 60_000
        for trade in reports[1].trades
    )



def test_missing_funding_history_is_not_silently_treated_as_zero():
    with pytest.raises(ValueError, match="funding history must be supplied"):
        run_backtest(candles(), "breakout")



def test_standalone_ict_sweep_reclaim_rule():
    data = candles(30)
    data[-1]["low"] = 98.0
    data[-1]["close"] = 100.0
    assert STRATEGIES["liquidity_sweep_reclaim"](data) == 1


def test_displacement_fvg_rule_requires_gap_and_large_impulse():
    data = [
        {"timestamp": i, "open": 100.0, "high": 100.2,
         "low": 99.9, "close": 100.1, "volume": 10.0}
        for i in range(24)
    ]
    data[-2].update({"open": 100.0, "high": 101.1, "low": 99.9, "close": 101.0})
    data[-1].update({"open": 101.0, "high": 101.3, "low": 100.5, "close": 101.2})
    assert STRATEGIES["displacement_fvg"](data) == 1


def test_vwap_reclaim_rule_uses_closed_ohlcv_window():
    data = [
        {"timestamp": i, "open": 100.0, "high": 100.2,
         "low": 99.8, "close": 100.0, "volume": 10.0}
        for i in range(25)
    ]
    data[-1].update({"open": 101.5, "high": 102.2, "low": 101.4, "close": 102.0})
    assert STRATEGIES["vwap_reclaim_ohlcv"](data) == 1


def test_volume_profile_approximation_is_separately_named():
    data = [
        {"timestamp": i, "open": 100.0, "high": 100.2,
         "low": 99.8, "close": 100.0, "volume": 100.0}
        for i in range(50)
    ]
    data[-1].update({"open": 110.0, "high": 111.0, "low": 109.0, "close": 110.5,
                     "volume": 1.0})
    assert STRATEGIES["volume_profile_ohlcv_approx"](data) == 1



@pytest.mark.asyncio
async def test_download_excludes_candles_closing_after_requested_end():
    rows = [
        [0, "1", "2", "0.5", "1.5", "10"],
        [3_600_000, "1.5", "2", "1", "1.8", "11"],
        [7_200_000, "1.8", "2.2", "1.7", "2", "12"],
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=rows)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result, _ = await download_klines(
            "BTCUSDT", "1h", 0, 10_000_000, client=client, now_ms=10_800_000,
        )
    finally:
        await client.aclose()
    assert [item["timestamp"] for item in result] == [0, 3_600_000]



def _zip_payload(filename: str, content: str) -> tuple[bytes, str]:
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(filename, content)
    payload = buffer.getvalue()
    return payload, sha256(payload).hexdigest()


@pytest.mark.asyncio
async def test_official_vision_monthly_klines_checksum_and_closed_rows():
    payload, digest = _zip_payload(
        "BTCUSDT-1h-1970-01.csv",
        "0,1,2,0.5,1.5,10,3599999,10,1,1,1,0\n"
        "3600000,1.5,2,1,1.8,11,7199999,10,1,1,1,0\n"
        "7200000,1.8,2.2,1.7,2,12,10799999,10,1,1,1,0\n",
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".CHECKSUM"):
            return httpx.Response(200, text=f"{digest} archive.zip")
        assert "/monthly/klines/BTCUSDT/1h/" in request.url.path
        return httpx.Response(200, content=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        candles_result, manifest = await download_klines_archive(
            "BTCUSDT", "1h", 0, 10_800_000, client=client,
            now_ms=1_706_745_600_000,
        )
    finally:
        await client.aclose()
    assert [item["timestamp"] for item in candles_result] == [0, 3_600_000, 7_200_000]
    assert manifest.raw_page_sha256 == (digest,)


@pytest.mark.asyncio
async def test_official_vision_funding_archive_keeps_timestamps_and_checksum():
    payload, digest = _zip_payload(
        "BTCUSDT-fundingRate-2023-01.csv",
        "calc_time,funding_interval_hours,last_funding_rate\n"
        "1672531200000,8,0.0001\n"
        "1672560000000,8,-0.0002\n",
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".CHECKSUM"):
            return httpx.Response(200, text=f"{digest} archive.zip")
        assert "/monthly/fundingRate/BTCUSDT/" in request.url.path
        return httpx.Response(200, content=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        records = await download_funding_rates_archive(
            "BTCUSDT", 1_672_531_200_000, 1_672_617_600_000,
            client=client, now_ms=1_706_745_600_000,
        )
    finally:
        await client.aclose()
    assert [item["funding_time"] for item in records] == [
        1_672_531_200_000, 1_672_560_000_000,
    ]
    assert records[0]["source_sha256"] == digest
