import asyncio

import pytest

from holm.engine_runtime import ENGINE_NAMES, EngineRegistry, SelfHealingEngine


def test_registry_exposes_all_sixteen_engines_and_records_metrics():
    registry = EngineRegistry()
    assert len(ENGINE_NAMES) == 16
    started = registry.start("major_liquidity")
    registry.success("major_liquidity", started, items=3)

    item = next(row for row in registry.snapshot() if row["name"] == "major_liquidity")
    assert item["status"] == "healthy"
    assert item["runs"] == 1
    assert item["successes"] == 1
    assert item["items_processed"] == 3
    assert item["items_checked"] == 0
    assert item["items_qualified"] == 0
    assert item["last_duration_seconds"] >= 0


def test_registry_does_not_store_exception_text():
    registry = EngineRegistry()
    started = registry.start("discovery_01")
    registry.failure("discovery_01", started, RuntimeError("secret token in URL"))

    item = next(row for row in registry.snapshot() if row["name"] == "discovery_01")
    assert item["status"] == "degraded"
    assert item["last_error"] == "RuntimeError"
    assert "secret" not in str(item)


@pytest.mark.asyncio
async def test_self_healing_recovers_stale_scan_with_one_bounded_retry(monkeypatch):
    import holm.engine_runtime as runtime

    registry = EngineRegistry()
    started = registry.start("coordinator")
    registry.failure("coordinator", started, RuntimeError("scan failed"))
    real_time = runtime.time.time()
    monkeypatch.setattr(runtime.time, "time", lambda: real_time + 600)

    engine = SelfHealingEngine(registry, max_attempts=2, cooldown_seconds=1)
    lock = asyncio.Lock()
    calls = 0

    async def recover():
        nonlocal calls
        calls += 1
        started = registry.start("coordinator")
        registry.success("coordinator", started, items=1)

    result = await engine.recover_stale_scan(
        lock, recover, stale_after_seconds=120
    )

    assert result == "recovered"
    assert calls == 1
    assert next(
        row for row in registry.snapshot() if row["name"] == "self_healing"
    )["successes"] == 1


@pytest.mark.asyncio
async def test_self_healing_never_starts_a_second_scan_while_scan_lock_is_held():
    registry = EngineRegistry()
    started = registry.start("coordinator")
    registry.failure("coordinator", started, RuntimeError("scan failed"))
    engine = SelfHealingEngine(registry)
    lock = asyncio.Lock()
    await lock.acquire()
    called = False

    async def recover():
        nonlocal called
        called = True

    try:
        result = await engine.recover_stale_scan(
            lock, recover, stale_after_seconds=0
        )
    finally:
        lock.release()

    assert result == "busy"
    assert called is False



def test_validation_engines_count_evidence_without_changing_read_only_pipeline():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    valid_buy = SimpleNamespace(
        direction="BUY",
        plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
            "risk_reward": 3.0,
        },
    )
    invalid_risk = SimpleNamespace(
        direction="SELL",
        plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
            "risk_reward": 2.0,
        },
    )
    result = SimpleNamespace(timeframe_analyses={
        "15m": valid_buy, "1h": invalid_risk,
    })

    record_analysis_validators(registry, [result])

    metrics = {item["name"]: item for item in registry.snapshot()}
    assert metrics["trend_validator"]["items_processed"] == 2
    assert metrics["trend_validator"]["items_checked"] == 2
    assert metrics["trend_validator"]["items_qualified"] == 2
    assert metrics["ict_validator"]["items_processed"] == 2
    assert metrics["ict_validator"]["items_checked"] == 2
    assert metrics["ict_validator"]["items_qualified"] == 2
    assert metrics["risk_validator"]["items_processed"] == 2
    assert metrics["risk_validator"]["items_checked"] == 2
    assert metrics["risk_validator"]["items_qualified"] == 1



@pytest.mark.asyncio
async def test_repeated_failed_scan_starts_do_not_reset_last_success_age(monkeypatch):
    import holm.engine_runtime as runtime

    registry = EngineRegistry()
    created = runtime.time.time()
    monkeypatch.setattr(runtime.time, "time", lambda: created + 600)
    started = registry.start("coordinator")
    registry.failure("coordinator", started, RuntimeError("still failing"))
    engine = SelfHealingEngine(registry, max_attempts=2, cooldown_seconds=1)
    calls = 0

    async def failed_recovery():
        nonlocal calls
        calls += 1

    result = await engine.recover_stale_scan(
        asyncio.Lock(), failed_recovery, stale_after_seconds=120
    )

    assert result == "failed"
    assert calls == 1


def test_registry_separates_checked_items_from_qualified_items():
    registry = EngineRegistry()
    started = registry.start("risk_validator")
    registry.success("risk_validator", started, items=8, qualified=3)

    item = next(
        row for row in registry.snapshot() if row["name"] == "risk_validator"
    )
    assert item["items_processed"] == 8
    assert item["items_checked"] == 8
    assert item["items_qualified"] == 3


def test_validator_reports_missing_plan_and_risk_rejection_reasons():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    no_plan = SimpleNamespace(
        direction="NEUTRAL", plan=None, plan_rejection_reason="non_directional"
    )
    bad_risk = SimpleNamespace(
        direction="BUY",
        plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 100.5, "take_profit": 104.0,
            "risk_reward": 2.0,
        },
    )
    record_analysis_validators(
        registry,
        [SimpleNamespace(timeframe_analyses={"15m": no_plan, "1h": bad_risk})],
    )
    metrics = {item["name"]: item for item in registry.snapshot()}
    assert metrics["ict_validator"]["rejection_reasons"] == {"non_directional": 1}
    assert metrics["risk_validator"]["rejection_reasons"] == {
        "non_directional": 1,
        "invalid_stop_target_geometry": 1,
    }


def test_ict_validator_does_not_use_exact_float_equality():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    frame = SimpleNamespace(
        direction="BUY",
        plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0 + 1e-10, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0,
            "risk_reward": 3.0,
        },
    )
    record_analysis_validators(
        registry, [SimpleNamespace(timeframe_analyses={"1h": frame})]
    )
    metrics = {item["name"]: item for item in registry.snapshot()}
    assert metrics["ict_validator"]["items_qualified"] == 1



def test_validators_reject_non_finite_numeric_evidence():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    invalid_ict = SimpleNamespace(
        direction="BUY",
        plan={
            "fvg_low": float("nan"),
            "fvg_high": 101.0,
            "entry_low": 100.0,
            "entry_high": 101.0,
            "stop_loss": 99.0,
            "take_profit": 104.0,
            "risk_reward": 3.0,
        },
    )
    invalid_risk = SimpleNamespace(
        direction="BUY",
        plan={
            "fvg_low": 100.0,
            "fvg_high": 101.0,
            "entry_low": 100.0,
            "entry_high": 101.0,
            "stop_loss": 99.0,
            "take_profit": float("inf"),
            "risk_reward": 3.0,
        },
    )
    record_analysis_validators(
        registry,
        [SimpleNamespace(timeframe_analyses={"15m": invalid_ict, "1h": invalid_risk})],
    )
    metrics = {item["name"]: item for item in registry.snapshot()}
    assert metrics["ict_validator"]["rejection_reasons"] == {
        "non_finite_fvg_or_entry_values": 1
    }
    assert metrics["risk_validator"]["rejection_reasons"] == {
        "non_finite_risk_values": 1
    }


def test_validator_metrics_separate_direction_threshold_and_plan_stages():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    frames = [
        SimpleNamespace(direction="BUY", score=82, plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0, "risk_reward": 3.0,
        }),
        SimpleNamespace(direction="SELL", score=70, plan=None,
                        plan_rejection_reason="below_signal_threshold"),
        SimpleNamespace(direction="NEUTRAL", score=0, plan=None,
                        direction_reason="direction_close_not_above_fast_mean"),
    ]
    record_analysis_validators(
        registry,
        [SimpleNamespace(timeframe_analyses={
            str(index): frame for index, frame in enumerate(frames)
        })],
    )
    metrics = {item["name"]: item for item in registry.snapshot()}
    trend = metrics["trend_validator"]
    ict = metrics["ict_validator"]
    risk = metrics["risk_validator"]
    assert trend["items_directional"] == 2
    assert trend["items_score_qualified"] == 1
    assert ict["items_with_plan"] == 1
    assert ict["items_qualified"] == 1
    assert risk["items_with_plan"] == 1
    assert risk["items_qualified"] == 1


def test_validator_metrics_separate_direction_threshold_and_plan_stages():
    from types import SimpleNamespace

    from holm.engine_runtime import record_analysis_validators

    registry = EngineRegistry()
    frames = [
        SimpleNamespace(direction="BUY", score=82, plan={
            "fvg_low": 100.0, "fvg_high": 101.0,
            "entry_low": 100.0, "entry_high": 101.0,
            "stop_loss": 99.0, "take_profit": 104.0, "risk_reward": 3.0,
        }),
        SimpleNamespace(direction="SELL", score=70, plan=None,
                        plan_rejection_reason="below_signal_threshold"),
        SimpleNamespace(direction="NEUTRAL", score=0, plan=None,
                        direction_reason="direction_close_not_above_fast_mean"),
    ]
    record_analysis_validators(
        registry,
        [SimpleNamespace(timeframe_analyses={
            str(index): frame for index, frame in enumerate(frames)
        })],
    )
    metrics = {item["name"]: item for item in registry.snapshot()}
    trend = metrics["trend_validator"]
    ict = metrics["ict_validator"]
    risk = metrics["risk_validator"]
    assert trend["items_directional"] == 2
    assert trend["items_score_qualified"] == 1
    assert ict["items_with_plan"] == 1
    assert ict["items_qualified"] == 1
    assert risk["items_with_plan"] == 1
    assert risk["items_qualified"] == 1
