from __future__ import annotations

from holm.hybrid import (
    FAMILY_WEIGHTS,
    StrategyEvidence,
    _score,
    compute_strategy_evidence,
    evaluate_hybrid,
)


def _candles(count: int = 100, trend: float = 0.2) -> list[dict[str, float | int]]:
    rows = []
    price = 100.0
    for index in range(count):
        prior = price
        price += trend
        rows.append({
            "timestamp": index * 3_600_000,
            "open": prior,
            "high": max(prior, price) + 0.15,
            "low": min(prior, price) - 0.15,
            "close": price,
            "volume": 100.0 + (index % 5),
        })
    return rows


def test_hybrid_returns_separate_fixed_and_adaptive_quality_scores():
    result = evaluate_hybrid({
        "15m": _candles(),
        "1h": _candles(),
        "4h": _candles(),
        "1d": _candles(),
    })
    assert 0 <= result.adaptive_quality_score <= 100
    assert 0 <= result.fixed_quality_score <= 100
    assert result.regime in FAMILY_WEIGHTS
    assert result.direction in {"BUY", "SELL", "NEUTRAL"}


def test_correlated_indicators_are_averaged_inside_their_family():
    evidence = [
        StrategyEvidence("ma", "structure", "1h", "BUY", 0.8, 0.8, "trend"),
        StrategyEvidence("breakout", "structure", "1h", "BUY", 0.8, 0.8, "breakout"),
        StrategyEvidence("momentum", "structure", "1h", "BUY", 0.8, 0.8, "momentum"),
    ]
    score, families, conflict, reason, direction = _score(
        evidence, FAMILY_WEIGHTS["default"]
    )
    assert families == {"structure": 0.8}
    assert score == 90
    assert not conflict
    assert reason is None
    assert direction == "BUY"


def test_material_opposing_families_are_a_hard_conflict():
    evidence = [
        StrategyEvidence("bos", "structure", "1h", "BUY", 0.9, 0.9, "bull BOS"),
        StrategyEvidence("sweep", "smc", "1h", "SELL", 0.9, 0.9, "bear sweep"),
    ]
    _, families, conflict, reason, direction = _score(
        evidence, FAMILY_WEIGHTS["default"]
    )
    assert families["structure"] > 0
    assert families["smc"] < 0
    assert conflict
    assert "BUY=structure" in reason
    assert direction == "NEUTRAL"


def test_ohlcv_does_not_claim_true_order_flow_when_trade_data_is_absent():
    result = evaluate_hybrid({"1h": _candles()})
    assert any("true_order_flow_not_fetched" in item for item in result.unavailable)
    assert not any(item.source == "aggregate_trades" for item in result.evidence)


def test_order_flow_evidence_is_only_emitted_when_trade_delta_is_supplied():
    result = evaluate_hybrid(
        {"1h": _candles()},
        order_flow={"1h": {
            "delta": 25.0, "total_volume": 100.0, "complete": True,
        }},
    )
    assert any(
        item.strategy == "aggregate_trade_delta"
        and item.source == "aggregate_trades"
        for item in result.evidence
    )


def test_adaptive_weights_change_with_detected_regime():
    bullish = _candles(trend=0.4)
    ranging = _candles(trend=0.0)
    bullish_result = evaluate_hybrid({"4h": bullish}, adaptive=True)
    fixed_result = evaluate_hybrid({"4h": bullish}, adaptive=False)
    range_result = evaluate_hybrid({"4h": ranging}, adaptive=True)
    assert bullish_result.weights == FAMILY_WEIGHTS["bull"]
    assert fixed_result.weights == FAMILY_WEIGHTS["default"]
    assert range_result.regime in {"range", "accumulation", "distribution"}


def test_invalid_or_insufficient_data_is_reported_without_directional_claim():
    result = evaluate_hybrid({"1h": _candles(20)})
    assert result.direction == "NEUTRAL"
    assert "1h:invalid_or_insufficient_ohlcv" in result.unavailable


def test_wyckoff_spring_uses_a_sweep_below_the_range_then_reclaim():
    rows = _candles(80, trend=0.0)
    for row in rows:
        row.update({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 100.0})
    rows[-1].update({
        "open": 99.6, "high": 100.2, "low": 98.8, "close": 99.8, "volume": 200.0,
    })
    result = evaluate_hybrid({"1h": rows})
    assert any(item.strategy == "wyckoff_spring" for item in result.evidence)



def test_aggregate_trade_summary_calculates_signed_delta_vwap_and_poc():
    from holm.hybrid import summarize_aggregate_trades

    summary = summarize_aggregate_trades([
        {"p": "100", "q": "2", "m": False},
        {"p": "102", "q": "1", "m": True},
        {"p": "101", "q": "1", "m": False},
    ])
    assert summary is not None
    assert summary["delta"] == 2.0
    assert summary["total_volume"] == 4.0
    assert summary["vwap"] == 100.75
    assert summary["trade_count"] == 3
    assert summary["complete"] is True


def test_malformed_aggregate_trade_data_is_not_used_as_order_flow():
    from holm.hybrid import summarize_aggregate_trades

    assert summarize_aggregate_trades([
        {"p": "nan", "q": "1", "m": False},
    ]) is None



def test_family_and_strategy_ablation_filters_remove_other_evidence():
    candles = _candles(trend=0.4)
    family_result = evaluate_hybrid(
        {"1h": candles}, enabled_families={"structure"}
    )
    strategy_result = evaluate_hybrid(
        {"1h": candles}, enabled_strategies={"trend_alignment"}
    )
    assert family_result.family_scores
    assert set(family_result.family_scores) == {"structure"}
    assert strategy_result.evidence
    assert {item.strategy for item in strategy_result.evidence} == {"trend_alignment"}


def test_every_scanner_can_evaluate_identical_hybrid_library_with_fixed_or_adaptive_weights():
    frames = {
        "15m": _candles(trend=0.1),
        "1h": _candles(trend=0.2),
        "4h": _candles(trend=0.3),
        "1d": _candles(trend=0.4),
    }
    fixed = evaluate_hybrid(frames, adaptive=False)
    adaptive = evaluate_hybrid(frames, adaptive=True)
    assert fixed.fixed_quality_score == fixed.adaptive_quality_score
    assert adaptive.fixed_quality_score == fixed.fixed_quality_score
    assert adaptive.adaptive_quality_score >= 0
    assert {item.timeframe for item in adaptive.evidence} >= {"15m", "1h", "4h", "1d"}



def test_low_liquidity_regime_uses_verified_quote_turnover():
    result = evaluate_hybrid(
        {"4h": _candles(trend=0.2)},
        quote_volume_usdt=1_000_000,
    )
    assert result.regime == "low_liquidity"
    assert result.weights == FAMILY_WEIGHTS["low_liquidity"]



def test_scanner_role_changes_only_adaptive_profile_not_fixed_baseline():
    frames = {
        "15m": _candles(trend=0.1),
        "1h": _candles(trend=0.2),
        "4h": _candles(trend=0.3),
        "1d": _candles(trend=0.4),
    }
    discovery = evaluate_hybrid(frames, scanner_role="discovery")
    major = evaluate_hybrid(frames, scanner_role="major_liquidity")
    high_vol = evaluate_hybrid(frames, scanner_role="high_volatility")

    assert major.weights["order_flow"] > discovery.weights["order_flow"]
    assert major.weights["structure"] > discovery.weights["structure"]
    assert high_vol.weights["momentum"] > discovery.weights["momentum"]
    assert high_vol.weights["smc"] > discovery.weights["smc"]
    assert (
        major.fixed_quality_score
        == discovery.fixed_quality_score
        == high_vol.fixed_quality_score
    )



def test_precomputed_evidence_reuses_identical_snapshot_without_changing_scores():
    frames = {
        "15m": _candles(trend=0.1),
        "1h": _candles(trend=0.2),
        "4h": _candles(trend=0.3),
    }
    evidence_snapshot = compute_strategy_evidence(frames)
    direct = evaluate_hybrid(frames)
    reused = evaluate_hybrid(frames, precomputed_evidence=evidence_snapshot)

    assert reused.evidence == direct.evidence
    assert reused.unavailable == direct.unavailable
    assert reused.regime == direct.regime
    assert reused.fixed_quality_score == direct.fixed_quality_score
    assert reused.adaptive_quality_score == direct.adaptive_quality_score
    assert reused.direction == direct.direction


def test_precomputed_evidence_supports_isolated_family_filtering():
    frames = {"1h": _candles(trend=0.4)}
    snapshot = compute_strategy_evidence(frames)
    isolated = evaluate_hybrid(
        frames,
        precomputed_evidence=snapshot,
        enabled_families={"structure"},
    )
    assert isolated.evidence
    assert {item.family for item in isolated.evidence} == {"structure"}

def test_quality_score_is_direction_neutral_for_mirrored_buy_and_sell_evidence():
    buy = [
        StrategyEvidence("trend", "structure", "1h", "BUY", 0.8, 0.8, "bull trend"),
        StrategyEvidence("smc", "smc", "1h", "BUY", 0.6, 0.9, "bull displacement"),
    ]
    sell = [
        StrategyEvidence("trend", "structure", "1h", "SELL", 0.8, 0.8, "bear trend"),
        StrategyEvidence("smc", "smc", "1h", "SELL", 0.6, 0.9, "bear displacement"),
    ]

    buy_score, _, buy_conflict, _, buy_direction = _score(
        buy, FAMILY_WEIGHTS["default"]
    )
    sell_score, _, sell_conflict, _, sell_direction = _score(
        sell, FAMILY_WEIGHTS["default"]
    )

    assert buy_score == sell_score
    assert buy_score > 50
    assert not buy_conflict and not sell_conflict
    assert buy_direction == "BUY"
    assert sell_direction == "SELL"


def test_conflicting_strong_families_remain_neutral_and_do_not_gain_quality():
    evidence = [
        StrategyEvidence("bos", "structure", "1h", "BUY", 0.9, 0.9, "bull BOS"),
        StrategyEvidence("sweep", "smc", "1h", "SELL", 0.9, 0.9, "bear sweep"),
    ]
    score, _, conflict, _, direction = _score(evidence, FAMILY_WEIGHTS["default"])
    assert conflict
    assert direction == "NEUTRAL"
    assert score == 50
