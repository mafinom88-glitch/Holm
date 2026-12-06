from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from holm import forward_cycle
from holm.engine_runtime import DISCOVERY_ENGINE_NAMES

INTERVAL_MS = {
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}
CUTOFF_MS = 40 * 86_400_000 + 1_000


def _kline(open_ms: int, interval_ms: int) -> list[object]:
    return [
        open_ms, "100", "103", "99", "101", "12",
        open_ms + interval_ms - 1, "1200", 10, "5", "500", "0",
    ]


def _client(*, short_interval: str | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/aggTrades"):
            start = int(request.url.params["startTime"])
            return httpx.Response(200, json=[
                {"a": 1, "p": "100.0", "q": "2.0", "T": start + 1, "m": False},
                {"a": 2, "p": "100.5", "q": "1.0", "T": start + 2, "m": True},
            ])
        interval = request.url.params["interval"]
        interval_ms = INTERVAL_MS[interval]
        if "startTime" in request.url.params:
            start = int(request.url.params["startTime"])
            return httpx.Response(200, json=[_kline(start, interval_ms)])
        if interval == short_interval:
            return httpx.Response(200, json=[])
        last_open = 40 * 86_400_000 - interval_ms
        first_open = last_open - 39 * interval_ms
        return httpx.Response(
            200,
            json=[
                _kline(first_open + index * interval_ms, interval_ms)
                for index in range(40)
            ],
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_forward_cycle_collects_all_timeframes_and_uses_next_bar_opens(monkeypatch):
    observed = {}

    def fake_evaluate(**kwargs):
        observed[kwargs["timeframe"]] = {
            "price": kwargs["live_price"],
            "flow": kwargs["order_flow"],
            "flow_status": kwargs["order_flow_status"],
            "flow_hash": kwargs["order_flow_source_sha256"],
            "quote_volume": kwargs["quote_volume_usdt"],
        }
        return [
            {"symbol": kwargs["symbol"], "timeframe": kwargs["timeframe"], "variant": "B"},
            {"symbol": kwargs["symbol"], "timeframe": kwargs["timeframe"], "variant": "D"},
        ]

    monkeypatch.setattr(forward_cycle, "evaluate_forward_snapshot", fake_evaluate)
    client = _client()
    result = forward_cycle.run_forward_cycle(
        {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
        observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
        run_id="cycle-1",
        source_sha="a" * 40,
        client=client,
        max_workers=1,
        agg_trade_weight_per_minute=120_000,
    )
    client.close()

    assert result["symbols_processed"] == 1
    assert len(result["candidate_events"]) == 8
    assert set(observed) == set(INTERVAL_MS)
    assert {value["price"] for value in observed.values()} == {100.0}
    assert all(value["flow_status"] == "COMPLETE" for value in observed.values())
    assert all(value["flow"]["15m"]["trade_count"] == 2 for value in observed.values())
    assert all(len(value["flow_hash"]) == 64 for value in observed.values())
    assert all(value["quote_volume"] > 0 for value in observed.values())
    assert result["coverage"]["BTCUSDT"]["closed_candles_per_timeframe"] == {
        timeframe: 40 for timeframe in INTERVAL_MS
    }


def test_forward_cycle_fails_closed_when_any_timeframe_is_incomplete(monkeypatch):
    monkeypatch.setattr(
        forward_cycle,
        "evaluate_forward_snapshot",
        lambda **kwargs: pytest.fail("incomplete cycle must not evaluate signals"),
    )
    client = _client(short_interval="1d")
    with pytest.raises(forward_cycle.ForwardCycleError, match="BTCUSDT 1d"):
        forward_cycle.run_forward_cycle(
            {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            run_id="cycle-2",
            source_sha="b" * 40,
            client=client,
            max_workers=1,
            agg_trade_weight_per_minute=120_000,
        )
    client.close()


def test_forward_cycle_rejects_invalid_market_or_scanner_assignment():
    with pytest.raises(ValueError, match="USD-M symbol"):
        forward_cycle.run_forward_cycle(
            {"BTCBUSD": {"scanner": "major", "scanner_role": "major_liquidity"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            run_id="cycle",
            source_sha="a" * 40,
            client=_client(),
        )
    with pytest.raises(ValueError, match="scanner assignment"):
        forward_cycle.run_forward_cycle(
            {"BTCUSDT": {"scanner": "major", "scanner_role": "unknown"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            run_id="cycle",
            source_sha="a" * 40,
            client=_client(),
        )

def test_forward_cycle_catches_up_every_unprocessed_closed_signal_candle(monkeypatch):
    seen = []

    def fake_evaluate(**kwargs):
        seen.append((kwargs["timeframe"], kwargs["candles"][kwargs["timeframe"]][-1]["timestamp"]))
        return [
            {"symbol": kwargs["symbol"], "timeframe": kwargs["timeframe"], "variant": "B"},
            {"symbol": kwargs["symbol"], "timeframe": kwargs["timeframe"], "variant": "D"},
        ]

    monkeypatch.setattr(forward_cycle, "evaluate_forward_snapshot", fake_evaluate)
    interval = INTERVAL_MS["15m"]
    last_open = 40 * 86_400_000 - interval
    first_open = last_open - 39 * interval
    prior_open = first_open + 37 * interval
    client = _client()
    result = forward_cycle.run_forward_cycle(
        {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
        observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
        run_id="catch-up",
        source_sha="c" * 40,
        client=client,
        max_workers=1,
        agg_trade_weight_per_minute=120_000,
        last_processed_ms={"BTCUSDT": {"15m": prior_open}},
    )
    client.close()

    first_unprocessed = first_open + 38 * interval
    assert len(result["candidate_events"]) == 8
    assert result["coverage"]["BTCUSDT"]["processed_signal_count"]["15m"] == 1
    assert result["processed_boundaries"]["BTCUSDT"]["15m"] == first_unprocessed

    next_client = _client()
    next_result = forward_cycle.run_forward_cycle(
        {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
        observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
        run_id="catch-up-2",
        source_sha="c" * 40,
        client=next_client,
        max_workers=1,
        agg_trade_weight_per_minute=120_000,
        last_processed_ms=result["processed_boundaries"],
    )
    next_client.close()
    assert len(next_result["candidate_events"]) == 2
    assert next_result["processed_boundaries"]["BTCUSDT"]["15m"] == last_open
    assert sum(1 for timeframe, _ in seen if timeframe == "15m") == 2


def test_forward_cycle_fails_closed_when_catch_up_history_has_a_gap(monkeypatch):
    monkeypatch.setattr(
        forward_cycle,
        "evaluate_forward_snapshot",
        lambda **kwargs: pytest.fail("gap must be detected before signal generation"),
    )
    interval = INTERVAL_MS["15m"]
    last_open = 40 * 86_400_000 - interval
    first_open = last_open - 39 * interval
    too_old = first_open - 2 * interval
    client = _client()
    with pytest.raises(forward_cycle.ForwardCycleError, match="closed-candle gap"):
        forward_cycle.run_forward_cycle(
            {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            run_id="gap",
            source_sha="d" * 40,
            client=client,
            max_workers=1,
            agg_trade_weight_per_minute=120_000,
            last_processed_ms={"BTCUSDT": {"15m": too_old}},
        )
    client.close()

def test_capture_window_start_boundaries_records_each_latest_closed_timeframe(monkeypatch):
    seen = []

    def fake_fetch(symbol, timeframe, *, cutoff_ms, limit, client):
        seen.append((symbol, timeframe, cutoff_ms, limit))
        interval = INTERVAL_MS[timeframe]
        open_ms = 40 * 86_400_000 - interval
        return [{
            "timestamp": open_ms,
            "close_time": open_ms + interval - 1,
        }]

    monkeypatch.setattr(forward_cycle, "fetch_closed_klines", fake_fetch)
    result = forward_cycle.capture_window_start_boundaries(
        {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
        observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
        max_workers=1,
    )
    assert result["symbol_universe"] == ["BTCUSDT"]
    assert set(result["boundaries"]["BTCUSDT"]) == set(INTERVAL_MS)
    assert len(seen) == 4
    assert all(item[3] == 1 for item in seen)


def test_capture_window_start_boundaries_fails_if_any_timeframe_is_missing(monkeypatch):
    def fake_fetch(symbol, timeframe, *, cutoff_ms, limit, client):
        if timeframe == "1d":
            return []
        return [{"timestamp": 0, "close_time": INTERVAL_MS[timeframe] - 1}]

    monkeypatch.setattr(forward_cycle, "fetch_closed_klines", fake_fetch)
    with pytest.raises(forward_cycle.ForwardCycleError, match="1d"):
        forward_cycle.capture_window_start_boundaries(
            {"BTCUSDT": {"scanner": "major_liquidity", "scanner_role": "major_liquidity"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            max_workers=1,
        )

def test_default_forward_assignments_cover_curated_20_and_15_scanner_roles():
    assignments = forward_cycle.default_forward_assignments()
    assert len(assignments) == 20
    assert list(assignments)[:4] == ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"]
    assert all(
        assignments[symbol]["scanner_role"] == "major_liquidity"
        for symbol in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT")
    )
    discovery = {
        assignment["scanner"]
        for assignment in assignments.values()
        if assignment["scanner_role"] == "discovery"
    }
    assert discovery.issubset(set(DISCOVERY_ENGINE_NAMES))
    assert len(discovery) == 13


def test_dynamic_high_volatility_assignment_matches_top_two_non_major_ranges():
    candles = {}
    ranges = {"AAAUSDT": 2.0, "BBBUSDT": 20.0, "CCCUSDT": 10.0}
    for symbol, range_pct in ranges.items():
        rows = []
        for index in range(96):
            open_ms = index * INTERVAL_MS["15m"]
            half_range = range_pct / 2
            rows.append({
                "timestamp": open_ms,
                "close_time": open_ms + INTERVAL_MS["15m"] - 1,
                "open": 100.0,
                "high": 100.0 + half_range,
                "low": 100.0 - half_range,
                "close": 100.0,
                "volume": 10.0,
            })
        candles[symbol] = {"15m": rows}
    close_ms = 96 * INTERVAL_MS["15m"] - 1
    assignments = forward_cycle._high_volatility_assignments(candles, set())
    assert assignments[close_ms] == {"BBBUSDT", "CCCUSDT"}


def test_default_forward_assignments_reject_empty_custom_universe():
    with pytest.raises(ValueError, match="non-empty"):
        forward_cycle.default_forward_assignments([])

def test_forward_cycle_requires_96_bars_for_dynamic_discovery_role(monkeypatch):
    monkeypatch.setattr(
        forward_cycle,
        "evaluate_forward_snapshot",
        lambda **kwargs: pytest.fail("insufficient volatility history must fail before signals"),
    )
    client = _client()
    with pytest.raises(forward_cycle.ForwardCycleError, match="96 required"):
        forward_cycle.run_forward_cycle(
            {"DOGEUSDT": {"scanner": "discovery_01", "scanner_role": "discovery"}},
            observed_at=datetime.fromtimestamp(CUTOFF_MS / 1000, tz=UTC),
            run_id="short-vol-history",
            source_sha="e" * 40,
            client=client,
            max_workers=1,
            agg_trade_weight_per_minute=120_000,
        )
    client.close()
