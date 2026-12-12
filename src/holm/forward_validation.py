from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from math import isclose, isfinite
from typing import Any

from holm.research import TIMEFRAME_MS, simulate_trade_path

FORWARD_VARIANTS = ("B", "D")
D_ABSTENTION_REGIME = "high_volatility"


def _digest(value: Any) -> str:
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def candle_snapshot_hash(
    candles: dict[str, list[dict[str, Any]]],
    *,
    order_flow: dict[str, dict[str, float | int | bool]] | None = None,
    order_flow_source_sha256: str | None = None,
    quote_volume_usdt: float | None = None,
) -> str:
    """Hash candles and every public order-flow/quote-volume input shared by B and D."""
    normalized_candles = {
        timeframe: [
            {
                key: row[key]
                for key in (
                    "timestamp", "close_time", "open", "high", "low", "close",
                    "volume", "quote_volume",
                )
                if key in row
            }
            for row in rows
        ]
        for timeframe, rows in sorted(candles.items())
    }
    return _digest({
        "candles": normalized_candles,
        "order_flow": order_flow,
        "order_flow_source_sha256": order_flow_source_sha256,
        "quote_volume_usdt": quote_volume_usdt,
    })


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def build_candidate_events(
    *,
    symbol: str,
    timeframe: str,
    signal_candle_open_ms: int,
    observed_at: datetime,
    run_id: str,
    source_sha: str,
    scanner: str,
    candles: dict[str, list[dict[str, Any]]],
    fixed_b_signal: Any,
    entry_observation_price: float | None = None,
    order_flow: dict[str, dict[str, float | int | bool]] | None = None,
    order_flow_source_sha256: str | None = None,
    order_flow_status: str = "NOT_REQUESTED",
    quote_volume_usdt: float | None = None,
) -> list[dict[str, Any]]:
    """Create paired B/D decision events from one immutable signal snapshot.

    D is the frozen B clone with the existing high_volatility abstention rule.
    No future candles are accepted here: callers pass context ending at the
    signal candle and persist its digest.
    """
    if timeframe not in TIMEFRAME_MS:
        raise ValueError("unsupported timeframe")
    if not symbol.endswith("USDT") or not symbol:
        raise ValueError("only USD-M USDT symbols are supported")
    if not run_id or not source_sha or not scanner:
        raise ValueError("run_id, source_sha, and scanner are required")
    if int(signal_candle_open_ms) < 0:
        raise ValueError("signal timestamp must be non-negative")
    if getattr(fixed_b_signal, "variant", None) != "B":
        raise ValueError("D must be derived from the frozen B signal")
    if entry_observation_price is not None and (
        not isfinite(float(entry_observation_price)) or float(entry_observation_price) <= 0
    ):
        raise ValueError("entry observation price must be finite and positive")
    if order_flow_status not in {"COMPLETE", "NO_TRADES", "NOT_AVAILABLE", "NOT_REQUESTED"}:
        raise ValueError("unsupported order-flow status")
    if quote_volume_usdt is not None and (
        not isfinite(float(quote_volume_usdt)) or float(quote_volume_usdt) < 0
    ):
        raise ValueError("quote volume must be finite and non-negative")
    if order_flow_source_sha256 is not None and (
        len(order_flow_source_sha256) != 64
        or any(character not in "0123456789abcdef" for character in order_flow_source_sha256)
    ):
        raise ValueError("order-flow source hash must be a lowercase SHA-256 digest")
    observed = _utc_iso(observed_at)
    signal_close_ms = int(signal_candle_open_ms) + TIMEFRAME_MS[timeframe] - 1
    signal_rows = candles.get(timeframe, [])
    if not any(int(row.get("timestamp", -1)) == int(signal_candle_open_ms)
               for row in signal_rows):
        raise ValueError("signal candle is missing from its point-in-time snapshot")
    for context_timeframe, rows in candles.items():
        if context_timeframe not in TIMEFRAME_MS:
            raise ValueError(f"unsupported context timeframe: {context_timeframe}")
        for row in rows:
            row_open = int(row.get("timestamp", -1))
            row_close = int(row.get(
                "close_time", row_open + TIMEFRAME_MS[context_timeframe] - 1
            ))
            if row_open < 0 or row_close > signal_close_ms:
                raise ValueError("future candle detected in point-in-time snapshot")
    snapshot_hash = candle_snapshot_hash(
        candles,
        order_flow=order_flow,
        order_flow_source_sha256=order_flow_source_sha256,
        quote_volume_usdt=quote_volume_usdt,
    )
    regime = str(fixed_b_signal.regime)
    plan = fixed_b_signal.plan
    if fixed_b_signal.ready and not plan:
        raise ValueError("READY signal must include a trade plan")
    if fixed_b_signal.ready:
        decision = "READY"
    elif fixed_b_signal.near_ready:
        decision = "WAITING"
    else:
        decision = "REJECTED"

    events = []
    for variant in FORWARD_VARIANTS:
        state = (
            "FILTERED_BY_D"
            if variant == "D" and regime == D_ABSTENTION_REGIME
            else decision
        )
        event_id = _digest({
            "run_id": run_id,
            "source_sha": source_sha,
            "symbol": symbol,
            "timeframe": timeframe,
            "signal_candle_open_ms": int(signal_candle_open_ms),
            "variant": variant,
            "decision_state": state,
            "candle_snapshot_sha256": snapshot_hash,
            "entry_observation_price": entry_observation_price,
            "order_flow": order_flow,
            "order_flow_source_sha256": order_flow_source_sha256,
            "order_flow_status": order_flow_status,
            "quote_volume_usdt": quote_volume_usdt,
        })
        events.append({
            "schema_version": 1,
            "event_id": event_id,
            "event_type": "candidate",
            "observed_at_utc": observed,
            "run_id": run_id,
            "source_sha": source_sha,
            "market": "BINANCE_USDM_FUTURES",
            "symbol": symbol,
            "timeframe": timeframe,
            "signal_candle_open_ms": int(signal_candle_open_ms),
            "variant": variant,
            "direction": str(fixed_b_signal.direction),
            "scanner": scanner,
            "regime": regime,
            "decision_state": state,
            "reason": (
                "D high_volatility abstention"
                if state == "FILTERED_BY_D"
                else (
                    getattr(fixed_b_signal, "decision_reason", None)
                    if state == "REJECTED" else None
                )
            ),
            "entry_low": float(plan["entry_low"]) if plan else None,
            "entry_high": float(plan["entry_high"]) if plan else None,
            "stop_loss": float(plan["stop_loss"]) if plan else None,
            "take_profit": float(plan["take_profit"]) if plan else None,
            "risk_reward": float(plan["risk_reward"]) if plan else None,
            "quality_score": int(fixed_b_signal.quality_score),
            "readiness_score": int(fixed_b_signal.readiness_score),
            "candle_snapshot_sha256": snapshot_hash,
            "entry_observation_price": (
                float(entry_observation_price)
                if entry_observation_price is not None else None
            ),
            "order_flow": order_flow,
            "order_flow_source_sha256": order_flow_source_sha256,
            "order_flow_status": order_flow_status,
            "quote_volume_usdt": quote_volume_usdt,
        })
    if events[0]["candle_snapshot_sha256"] != events[1]["candle_snapshot_sha256"]:
        raise AssertionError("B and D must share an identical candle snapshot")
    return events



def apply_variant_cooldowns(
    candidate_events: list[dict[str, Any]],
    prior_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Apply the replay's independent per-symbol/timeframe B and D trade cooldowns.

    A READY trade blocks that variant until its outcome matures. Once matured,
    the next eligible signal candle is signal_open + max(1, bars_held) intervals.
    Cooldown-suppressed signals remain auditable as COOLDOWN_BLOCKED events.
    """
    outcomes = {
        str(event["candidate_event_id"]): event
        for event in prior_events
        if event.get("event_type") == "outcome"
    }
    grouped_prior: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for event in prior_events:
        if (
            event.get("event_type") != "candidate"
            or event.get("decision_state") != "READY"
        ):
            continue
        timeframe = str(event["timeframe"])
        if timeframe not in TIMEFRAME_MS:
            raise ValueError("unsupported timeframe in prior cooldown event")
        key = (str(event["symbol"]), timeframe, str(event["variant"]))
        grouped_prior.setdefault(key, []).append(event)

    cooldowns: dict[tuple[str, str, str], dict[str, Any]] = {}
    for key, candidates in grouped_prior.items():
        candidates.sort(key=lambda event: int(event["signal_candle_open_ms"]))
        previous_until: int | None = None
        previous_pending = False
        for candidate in candidates:
            signal_open_ms = int(candidate["signal_candle_open_ms"])
            if previous_pending:
                raise ValueError(f"overlapping READY trades before prior outcome for {key}")
            if previous_until is not None and signal_open_ms < previous_until:
                raise ValueError(f"READY trade violates prior variant cooldown for {key}")
            outcome = outcomes.get(str(candidate["event_id"]))
            if outcome is None:
                previous_pending = True
                previous_until = None
            else:
                previous_until = signal_open_ms + max(
                    1, int(outcome["bars_held"])
                ) * TIMEFRAME_MS[key[1]]
        if previous_pending:
            cooldowns[key] = {"pending": True, "until_ms": None}
        elif previous_until is not None:
            cooldowns[key] = {"pending": False, "until_ms": previous_until}

    result: list[dict[str, Any]] = []
    for original in candidate_events:
        event = dict(original)
        key = (
            str(event["symbol"]),
            str(event["timeframe"]),
            str(event["variant"]),
        )
        state = cooldowns.get(key)
        if state is None:
            result.append(event)
            continue
        signal_open_ms = int(event["signal_candle_open_ms"])
        blocked = state["pending"] or signal_open_ms < int(state["until_ms"])
        if not blocked:
            result.append(event)
            continue
        reason = (
            "prior READY trade remains unresolved"
            if state["pending"]
            else f"variant cooldown until candle open {state['until_ms']}"
        )
        prior_id = str(event["event_id"])
        event["source_event_id"] = prior_id
        event["event_id"] = _digest({
            "source_event_id": prior_id,
            "decision_state": "COOLDOWN_BLOCKED",
            "reason": reason,
        })
        event["decision_state"] = "COOLDOWN_BLOCKED"
        event["reason"] = reason
        event["cooldown_until_ms"] = state["until_ms"]
        result.append(event)
    return result

def mature_candidate_outcome(
    candidate: dict[str, Any],
    future_candles: list[dict[str, Any]],
    *,
    observed_at: datetime,
    max_bars: int = 500,
    fee_bps_per_side: float = 5.0,
    slippage_bps_per_side: float = 3.0,
) -> dict[str, Any] | None:
    """Return an immutable outcome event only when the trade is decisive.

    None means still pending: no entry yet, no exit yet, or insufficient
    horizon. Filtered and non-READY candidates are never simulated as trades.
    """
    if candidate.get("event_type") != "candidate":
        raise ValueError("candidate event required")
    if candidate.get("decision_state") != "READY":
        return None
    timeframe = candidate["timeframe"]
    if timeframe not in TIMEFRAME_MS:
        raise ValueError("unsupported timeframe")
    if max_bars < 1:
        raise ValueError("max_bars must be positive")
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    first_eligible_open = (
        int(candidate["signal_candle_open_ms"]) + TIMEFRAME_MS[timeframe]
    )
    cutoff_ms = int(observed_at.astimezone(UTC).timestamp() * 1000)
    supplied = sorted(
        (
            row for row in future_candles
            if int(row.get("timestamp", -1)) >= first_eligible_open
        ),
        key=lambda row: int(row["timestamp"]),
    )
    timestamps = [int(row["timestamp"]) for row in supplied]
    if len(timestamps) != len(set(timestamps)):
        raise ValueError("duplicate future candle timestamps")
    if not supplied or timestamps[0] != first_eligible_open:
        return None

    # Only a contiguous sequence of fully closed bars can establish an exit
    # or complete the evaluation horizon. Never jump over missing candles.
    bars: list[dict[str, Any]] = []
    expected_open = first_eligible_open
    for row in supplied:
        row_open = int(row["timestamp"])
        row_close = int(
            row.get("close_time", row_open + TIMEFRAME_MS[timeframe] - 1)
        )
        if row_open != expected_open:
            break
        if row_close > cutoff_ms:
            raise ValueError("future or unclosed outcome candle detected")
        bars.append(row)
        expected_open += TIMEFRAME_MS[timeframe]
        if len(bars) >= max_bars:
            break

    if not bars:
        return None
    observed_entry = candidate.get("entry_observation_price")
    if observed_entry is not None and not isclose(
        float(observed_entry), float(bars[0]["open"]), rel_tol=1e-9, abs_tol=1e-12
    ):
        raise ValueError("first future candle open does not match recorded entry observation")
    trade = simulate_trade_path(
        bars,
        variant=candidate["variant"],
        symbol=candidate["symbol"],
        timeframe=timeframe,
        signal_candle_open_ms=int(candidate["signal_candle_open_ms"]),
        direction=candidate["direction"],
        plan={
            "entry_low": candidate["entry_low"],
            "entry_high": candidate["entry_high"],
            "stop_loss": candidate["stop_loss"],
            "take_profit": candidate["take_profit"],
            "risk_reward": candidate["risk_reward"],
        },
        regime=candidate["regime"],
        scanner=candidate["scanner"],
        quality_score=candidate["quality_score"],
        readiness_score=candidate["readiness_score"],
        plan_risk_reward=candidate["risk_reward"],
        fee_bps_per_side=fee_bps_per_side,
        slippage_bps_per_side=slippage_bps_per_side,
        max_bars=max_bars,
    )
    decisive = trade.outcome in {"WIN", "LOSS", "AMBIGUOUS"}
    horizon_complete = len(bars) >= max_bars
    if not decisive and not horizon_complete:
        return None
    outcome = (
        "HORIZON_CLOSE" if trade.outcome == "NO_EXIT"
        else "NO_ENTRY_MATURED" if trade.outcome == "NO_ENTRY"
        else trade.outcome
    )
    latest_bar = int(bars[-1]["timestamp"]) if bars else None
    event_id = _digest({
        "candidate_event_id": candidate["event_id"],
        "latest_bar_timestamp": latest_bar,
        "outcome": outcome,
    })
    return {
        "schema_version": 1,
        "event_id": event_id,
        "event_type": "outcome",
        "observed_at_utc": _utc_iso(observed_at),
        "run_id": candidate["run_id"],
        "source_sha": candidate["source_sha"],
        "candidate_event_id": candidate["event_id"],
        "market": candidate["market"],
        "symbol": candidate["symbol"],
        "timeframe": timeframe,
        "variant": candidate["variant"],
        "outcome": outcome,
        "net_r": trade.net_r,
        "net_bps": trade.net_bps,
        "bars_held": trade.bars_held,
        "false_positive": trade.false_positive,
        "horizon_bars": max_bars,
        "observed_bars": len(bars),
        "latest_bar_timestamp_ms": latest_bar,
        "fee_bps_per_side": fee_bps_per_side,
        "slippage_bps_per_side": slippage_bps_per_side,
    }
