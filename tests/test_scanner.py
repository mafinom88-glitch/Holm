import pytest

from holm.analysis import Analysis
from holm.config import Settings
from holm.scanner import _combine_timeframes


def _analysis(direction="BUY", score=80):
    return Analysis("BTCUSDT", direction, score, "HIGH")


def _candles():
    return [
        {"open": 100, "high": 102, "low": 99, "close": 101, "volume": 10}
        for _ in range(50)
    ]


def test_opposing_timeframes_keep_independent_opportunities(monkeypatch):
    import holm.scanner as scanner

    def fake_plan(direction, candles, timeframe):
        return {
            "direction": direction,
            "entry_low": 100,
            "entry_high": 101,
            "fvg_low": 100,
            "fvg_high": 101,
            "stop_loss": 99 if direction == "BUY" else 102,
            "take_profit": 104 if direction == "BUY" else 97,
            "risk_reward": 2.0,
            "target_source": "test",
            "entry_condition": "test condition",
            "invalidation": f"{timeframe} close invalidates setup",
            "basis": timeframe,
        }

    monkeypatch.setattr(scanner, "build_trade_plan", fake_plan)
    timeframes = ("15m", "1h", "4h", "1d")
    analyses = {
        "15m": _analysis("BUY"),
        "1h": _analysis("SELL"),
        "4h": _analysis("SELL"),
        "1d": _analysis("BUY"),
    }
    candles = {timeframe: _candles() for timeframe in timeframes}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.status == "ALERT_CANDIDATE"
    assert result.timeframe_analyses["15m"].direction == "BUY"
    assert result.timeframe_analyses["1h"].direction == "SELL"
    assert result.timeframe_analyses["4h"].direction == "SELL"
    assert result.timeframe_analyses["1d"].direction == "BUY"
    assert all(
        item.status == "ALERT_CANDIDATE" and item.plan
        for item in result.timeframe_analyses.values()
    )
    assert any(
        "Different timeframes show opposing opportunities" in item
        for item in result.cautions
    )


def test_missing_timeframe_does_not_veto_other_valid_frames(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(
        scanner, "build_trade_plan",
        lambda direction, candles, timeframe: {"direction": direction, "basis": timeframe},
    )
    analyses = {
        "15m": _analysis("BUY"),
        "1h": _analysis("SELL"),
        "4h": _analysis("SELL"),
    }
    candles = {timeframe: _candles() for timeframe in analyses}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.timeframe_analyses["1d"].status == "NO_DATA"
    assert result.timeframe_analyses["15m"].status == "ALERT_CANDIDATE"
    assert result.timeframe_analyses["1h"].status == "ALERT_CANDIDATE"
    assert result.status == "ALERT_CANDIDATE"


def test_no_plan_means_no_alert_even_when_score_is_high(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(scanner, "build_trade_plan", lambda *args: None)
    analyses = {timeframe: _analysis("BUY") for timeframe in ("15m", "1h", "4h", "1d")}
    candles = {timeframe: _candles() for timeframe in analyses}

    result = _combine_timeframes("BTCUSDT", "Spot", analyses, candles, 75)

    assert result.status == "NO_SIGNAL"
    assert all(item.status == "NO_SIGNAL" for item in result.timeframe_analyses.values())


@pytest.mark.asyncio
async def test_crypto_universe_scanner_rotates_through_batches(monkeypatch):
    import holm.scanner as scanner

    class FakeClient:
        async def tradable_universe(self):
            return [
                ("spot", "AAAUSDT"), ("spot", "BBBUSDT"),
                ("futures", "AAAUSDT"), ("futures", "CCCUSDT"),
            ]

    scanned = []

    async def fake_analyze(client, symbol, min_score, settings, futures=False):
        scanned.append(("futures" if futures else "spot", symbol))
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_crypto", fake_analyze)
    first, cursor, universe = await scanner.scan_market_universe_batch(
        FakeClient(), Settings(), cursor=0, batch_size=2
    )
    second, next_cursor, _ = await scanner.scan_market_universe_batch(
        FakeClient(), Settings(), cursor=cursor, batch_size=2
    )

    assert len(first) == len(second) == 2
    assert len(universe) == 4
    assert next_cursor == 0
    assert scanned == universe


@pytest.mark.asyncio
async def test_fx_universe_scanner_rotates_through_provider_pairs(monkeypatch):
    import holm.scanner as scanner

    class FakeClient:
        async def available_forex_symbols(self):
            return ["EURUSD", "GBPUSD", "USDJPY"]

    scanned = []

    async def fake_analyze(client, symbol, min_score):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_fx", fake_analyze)
    first, cursor, symbols = await scanner.scan_fx_universe_batch(
        FakeClient(), Settings(), cursor=0, batch_size=2
    )
    second, next_cursor, _ = await scanner.scan_fx_universe_batch(
        FakeClient(), Settings(), cursor=cursor, batch_size=1
    )

    assert len(first) == 2
    assert len(second) == 1
    assert symbols == ["EURUSD", "GBPUSD", "USDJPY"]
    assert next_cursor == 0
    assert scanned == ["EURUSD", "GBPUSD", "USDJPY"]


@pytest.mark.asyncio
async def test_crypto_scanner_prioritizes_core_spot_and_futures_markets(monkeypatch):
    import holm.scanner as scanner

    universe = [
        ("spot", "ZZZUSDT"), ("futures", "ZZZUSDT"),
        ("spot", "BTCUSDT"), ("futures", "BTCUSDT"),
        ("spot", "ETHUSDT"), ("futures", "ETHUSDT"),
    ]

    class FakeClient:
        async def tradable_universe(self):
            return universe

    scanned = []

    async def fake_analyze(client, symbol, min_score, settings, futures=False):
        scanned.append(("futures" if futures else "spot", symbol))
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_crypto", fake_analyze)
    results, cursor, returned_universe = await scanner.scan_market_universe_batch(
        FakeClient(), Settings(), cursor=0, batch_size=2
    )

    assert len(results) == 2
    assert scanned == [("spot", "BTCUSDT"), ("spot", "ZZZUSDT")]
    assert cursor == 1
    assert returned_universe == universe

    scanned.clear()
    results, cursor, _ = await scanner.scan_market_universe_batch(
        FakeClient(), Settings(), cursor=cursor, batch_size=2
    )
    assert len(results) == 2
    assert scanned == [("futures", "BTCUSDT"), ("futures", "ZZZUSDT")]
    assert cursor == 2


@pytest.mark.asyncio
async def test_fx_scanner_prioritizes_core_pairs_without_dropping_other_pairs(monkeypatch):
    import holm.scanner as scanner

    universe = ["NZDJPY", "USDJPY", "EURUSD", "AUDCAD"]

    class FakeClient:
        async def available_forex_symbols(self):
            return universe

    scanned = []

    async def fake_analyze(client, symbol, min_score):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_fx", fake_analyze)
    results, cursor, returned_universe = await scanner.scan_fx_universe_batch(
        FakeClient(), Settings(), cursor=0, batch_size=2
    )

    assert len(results) == 2
    assert scanned == ["EURUSD", "NZDJPY"]
    assert cursor == 2
    assert returned_universe == universe


def test_alert_evidence_names_the_same_fvg_as_the_entry_plan(monkeypatch):
    import holm.scanner as scanner

    plan = {
        "direction": "SELL",
        "entry_low": 0.06041,
        "entry_high": 0.06056,
        "fvg_low": 0.06041,
        "fvg_high": 0.06056,
        "stop_loss": 0.06104,
        "take_profit": 0.05915,
        "risk_reward": 2.0,
        "entry_condition": "Wait for a retest of the bearish FVG and a bearish close from the zone",
        "invalidation": "15m close above 0.06056 invalidates this setup",
        "basis": "15m unfilled FVG",
    }
    monkeypatch.setattr(scanner, "build_trade_plan", lambda *args: plan)
    analyses = {timeframe: _analysis("SELL") for timeframe in ("15m", "1h", "4h", "1d")}
    analyses["15m"].evidence = [
        "Candidate bearish FVG 0.06085-0.06101; zone not tested"
    ]
    candles = {timeframe: _candles() for timeframe in analyses}

    result = _combine_timeframes("AAAUSDT", "Futures", analyses, candles, 75)
    frame = result.timeframe_analyses["15m"]

    assert frame.plan["entry_low"] == frame.plan["fvg_low"]
    assert frame.plan["entry_high"] == frame.plan["fvg_high"]
    assert not any("0.06085-0.06101" in note for note in frame.evidence)
    assert any("0.06041-0.06056" in note for note in frame.evidence)



def test_closed_candles_excludes_current_open_bar_and_future_bars():
    from holm.scanner import _closed_candles

    candles = [
        {"timestamp": 0, "close": 10},
        {"timestamp": 900_000, "close": 11},
        {"timestamp": 1_800_000, "close": 12},
    ]

    assert _closed_candles(candles, 900, now_ms=1_800_000) == candles[:2]


def test_closed_candles_keeps_bar_exactly_at_close_boundary():
    from holm.scanner import _closed_candles

    candles = [
        {"timestamp": 0, "close": 10},
        {"timestamp": 900_000, "close": 11},
    ]

    assert _closed_candles(candles, 900, now_ms=900_000) == candles[:1]



@pytest.mark.asyncio
async def test_fx_scanner_revisits_core_pairs_during_long_universe_rotation(monkeypatch):
    import holm.scanner as scanner

    long_tail = [
        "NZDJPY", "AUDCAD", "CADJPY", "CHFJPY", "EURNZD",
        "GBPAUD", "GBPCAD", "NZDUSD", "EURCAD", "AUDNZD",
        "CADCHF", "EURGBP", "GBPNZD", "NZDCAD", "EURAUD",
    ]
    universe = [
        "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "XAUUSD",
        *long_tail,
    ]

    class FakeClient:
        async def available_forex_symbols(self):
            return universe

    scanned = []

    async def fake_analyze(client, symbol, min_score):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_fx", fake_analyze)
    cursor = 0
    for _ in range(19):
        results, cursor, _ = await scanner.scan_fx_universe_batch(
            FakeClient(), Settings(), cursor=cursor, batch_size=1
        )
        assert len(results) == 1

    assert scanned[0::6] == ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"]
    assert [symbol for index, symbol in enumerate(scanned) if index % 6 != 0] == long_tail
    assert cursor == 19
