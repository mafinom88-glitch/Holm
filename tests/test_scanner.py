import asyncio

import pytest

from holm.analysis import Analysis
from holm.config import Settings
from holm.engine_runtime import EngineRegistry
from holm.scanner import _combine_timeframes


def _analysis(direction='BUY', score=80):
    return Analysis('BTCUSDT', direction, score, 'HIGH')


def _candles():
    return [
        {'open': 100, 'high': 102, 'low': 99, 'close': 101, 'volume': 10}
        for _ in range(50)
    ]


def test_opposing_timeframes_keep_independent_opportunities(monkeypatch):
    import holm.scanner as scanner

    def fake_plan(direction, candles, timeframe):
        return {
            'direction': direction,
            'entry_low': 100,
            'entry_high': 101,
            'fvg_low': 100,
            'fvg_high': 101,
            'stop_loss': 99 if direction == 'BUY' else 102,
            'take_profit': 104 if direction == 'BUY' else 97,
            'risk_reward': 2.0,
            'target_source': 'test',
            'entry_condition': 'test',
            'invalidation': f'{timeframe} close invalidates',
            'basis': timeframe,
        }

    monkeypatch.setattr(scanner, 'build_trade_plan', fake_plan)
    frames = ('15m', '1h', '4h', '1d')
    analyses = {
        '15m': _analysis('BUY'),
        '1h': _analysis('SELL'),
        '4h': _analysis('SELL'),
        '1d': _analysis('BUY'),
    }
    result = _combine_timeframes(
        'BTCUSDT', 'Futures', analyses, {key: _candles() for key in frames}, 75
    )
    assert result.status == 'ALERT_CANDIDATE'
    assert [result.timeframe_analyses[key].direction for key in frames] == [
        'BUY', 'SELL', 'SELL', 'BUY'
    ]
    assert any(
        'Different timeframes show opposing opportunities' in item
        for item in result.cautions
    )


def test_missing_timeframe_does_not_veto_other_valid_frames(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(
        scanner, 'build_trade_plan', lambda direction, candles, timeframe: {
            'direction': direction, 'basis': timeframe
        }
    )
    analyses = {
        '15m': _analysis('BUY'),
        '1h': _analysis('SELL'),
        '4h': _analysis('SELL'),
    }
    result = _combine_timeframes(
        'BTCUSDT', 'Futures', analyses, {key: _candles() for key in analyses}, 75
    )
    assert result.timeframe_analyses['1d'].status == 'NO_DATA'
    missing_audit = result.timeframe_analyses['1d'].specialist_diagnostics
    assert missing_audit["mode"] == "SHADOW_ONLY"
    assert missing_audit["observed_count"] == 0
    assert missing_audit["abstained_count"] == 6
    assert result.status == 'ALERT_CANDIDATE'


def test_no_plan_means_no_alert_even_when_score_is_high(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(scanner, 'build_trade_plan', lambda *args: None)
    analyses = {key: _analysis() for key in ('15m', '1h', '4h', '1d')}
    result = _combine_timeframes(
        'BTCUSDT', 'Futures', analyses, {key: _candles() for key in analyses}, 75
    )
    assert result.status == 'NO_SIGNAL'


@pytest.mark.asyncio
async def test_scanner_uses_only_futures_and_rotates_batches(monkeypatch):
    import holm.scanner as scanner

    class Client:
        async def tradable_universe(self, **kwargs):
            return [
                ('futures', 'AAAUSDT'),
                ('futures', 'BBBUSDT'),
                ('futures', 'CCCUSDT'),
            ]

    scanned = []

    async def fake_analyze(client, symbol, min_score, settings):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, 'analyze_crypto', fake_analyze)
    first, cursor, universe = await scanner.scan_market_universe_batch(
        Client(), Settings(), 0, 2
    )
    second, next_cursor, _ = await scanner.scan_market_universe_batch(
        Client(), Settings(), cursor, 2
    )
    assert len(first) == len(second) == 2
    assert len(universe) == 3
    assert next_cursor == 1
    assert scanned == ['AAAUSDT', 'BBBUSDT', 'CCCUSDT', 'AAAUSDT']


def test_alert_evidence_names_the_same_fvg_as_the_entry_plan(monkeypatch):
    import holm.scanner as scanner

    plan = {
        'direction': 'SELL',
        'entry_low': 0.06041,
        'entry_high': 0.06056,
        'fvg_low': 0.06041,
        'fvg_high': 0.06056,
        'stop_loss': 0.06104,
        'take_profit': 0.05915,
        'risk_reward': 2.0,
        'entry_condition': 'Wait for a retest',
        'invalidation': '15m close above 0.06056',
        'basis': '15m FVG',
    }
    monkeypatch.setattr(scanner, 'build_trade_plan', lambda *args: plan)
    analyses = {key: _analysis('SELL') for key in ('15m', '1h', '4h', '1d')}
    analyses['15m'].evidence = [
        'Candidate bearish FVG 0.06085-0.06101; zone not tested'
    ]
    result = _combine_timeframes(
        'AAAUSDT', 'Futures', analyses, {key: _candles() for key in analyses}, 75
    )
    notes = result.timeframe_analyses['15m'].evidence
    assert any('0.06041-0.06056' in item for item in notes)
    assert not any('0.06085-0.06101' in item for item in notes)


def test_closed_candles_excludes_open_and_future_bars():
    from holm.scanner import _closed_candles

    candles = [{'timestamp': 0}, {'timestamp': 900000}, {'timestamp': 1800000}]
    assert _closed_candles(candles, 900, now_ms=1800000) == candles[:2]


@pytest.mark.asyncio
async def test_major_crypto_assets_are_prioritized_before_long_tail(monkeypatch):
    import holm.scanner as scanner

    class Client:
        async def tradable_universe(self, **kwargs):
            # Deliberately alphabetic/unranked provider order.
            return [
                ("futures", "AAAUSDT"),
                ("futures", "BTCUSDT"),
                ("futures", "ETHUSDT"),
                ("futures", "BBBUSDT"),
                ("futures", "SOLUSDT"),
                ("futures", "CCCUSDT"),
                ("futures", "BNBUSDT"),
            ]

    scanned = []

    async def fake_analyze(client, symbol, min_score, settings):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_crypto", fake_analyze)
    results, cursor, universe = await scanner.scan_market_universe_batch(
        Client(), Settings(), 0, 4
    )

    assert len(results) == 4
    assert scanned == ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"]
    assert cursor == 0


def test_major_crypto_priority_is_curated_and_futures_only():
    from holm.scanner import MAJOR_CRYPTO_PRIORITY

    assert MAJOR_CRYPTO_PRIORITY[:5] == (
        "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"
    )
    assert all(symbol.endswith("USDT") for symbol in MAJOR_CRYPTO_PRIORITY)
    assert len(MAJOR_CRYPTO_PRIORITY) == len(set(MAJOR_CRYPTO_PRIORITY))



@pytest.mark.asyncio
async def test_scan_batch_runs_symbol_analyses_concurrently_with_worker_limit(monkeypatch):
    import holm.scanner as scanner

    class Client:
        volatility_priority = []

        async def tradable_universe(self, **kwargs):
            return [("futures", f"COIN{index}USDT") for index in range(8)]

    active = 0
    peak = 0

    async def fake_analyze(client, symbol, min_score, settings):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_crypto", fake_analyze)
    settings = Settings(scan_worker_count=3, analysis_timeout_seconds=3)
    registry = EngineRegistry()

    results, _, _ = await scanner.scan_market_universe_batch(
        Client(), settings, 0, 8, engine_registry=registry,
    )

    assert len(results) == 8
    assert 1 < peak <= 3
    assert sum(
        item["successes"] for item in registry.snapshot()
        if item["name"].startswith("discovery_")
    ) == 8


@pytest.mark.asyncio
async def test_specialized_major_and_volatility_engines_receive_dedicated_symbols(monkeypatch):
    import holm.scanner as scanner

    class Client:
        volatility_priority = ["VOL1USDT", "VOL2USDT"]

        async def tradable_universe(self, **kwargs):
            return [
                ("futures", "BTCUSDT"), ("futures", "ETHUSDT"),
                ("futures", "VOL1USDT"), ("futures", "VOL2USDT"),
                ("futures", "AAAUSDT"), ("futures", "BBBUSDT"),
            ]

    scanned = []

    async def fake_analyze(client, symbol, min_score, settings):
        scanned.append(symbol)
        return _analysis()

    monkeypatch.setattr(scanner, "analyze_crypto", fake_analyze)
    results, _, _ = await scanner.scan_market_universe_batch(
        Client(), Settings(), 0, 5,
    )

    assert len(results) == 5
    assert scanned[:2] == ["BTCUSDT", "ETHUSDT"]
    assert scanned[2:4] == ["VOL1USDT", "VOL2USDT"]


def test_scanner_attaches_shadow_specialist_audit_without_changing_signal(monkeypatch):
    import holm.scanner as scanner

    monkeypatch.setattr(
        scanner, "build_trade_plan",
        lambda direction, candles, timeframe: {
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
            "risk_reward": 3.0,
        },
    )
    analyses = {key: _analysis("BUY", 80) for key in ("15m", "1h", "4h", "1d")}
    candles = {key: _candles() for key in analyses}
    before = {key: (value.direction, value.score, value.status) for key, value in analyses.items()}

    result = _combine_timeframes("BTCUSDT", "Futures", analyses, candles, 75)

    assert result.status == "ALERT_CANDIDATE"
    assert result.score >= 75
    assert result.specialist_diagnostics["15m"]["mode"] == "SHADOW_ONLY"
    assert result.specialist_diagnostics["15m"]["changes_signal_score"] is False
    assert result.specialist_diagnostics["15m"]["changes_signal_eligibility"] is False
    assert all(frame.specialist_diagnostics is not None
               for frame in result.timeframe_analyses.values())
    assert before == {
        key: (value.direction, value.score, value.status)
        for key, value in analyses.items()
    }
