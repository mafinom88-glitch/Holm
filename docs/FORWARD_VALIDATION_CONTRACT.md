# Holm forward validation: implementation contract

Status: design contract only. This document does not start a run, change production behavior, or approve promotion.

## Purpose

Evaluate the already-frozen B and D research variants on a genuinely new, untouched Binance USD-M Futures observation window. Historical June-November 2026 replay results are not forward evidence and must never be relabeled as such.

## Non-negotiable invariants

- Research-only; public market data only; Binance USD-M Futures only.
- No API key, account endpoint, order endpoint, Telegram send, production database write, deployment, or VPS service restart.
- Freeze B and D definitions, signal code, readiness/entry gates, risk model, and execution simulator for the entire observation window.
- Keep costs at 5 bps fee per side and 3 bps slippage per side.
- No parameter, symbol-universe, threshold, timeframe, or filter changes after the window starts.
- Every run has a hard 120-minute timeout. Missing data, checksum mismatch, incomplete processing, or timeout is FAIL/INCONCLUSIVE, never PASS.
- Record rejected, expired, invalidated, and no-entry candidates as well as READY entries. Do not count WAITING/NEAR_READY as trades.
- A readiness/quality score is not a probability of profit.

## Window and point-in-time discipline

1. At initialization, record the UTC start time, source commit SHA, frozen B/D configuration hashes, symbol/timeframe universe, cost assumptions, and the latest fully closed candle timestamp available for every symbol/timeframe.
2. Start the untouched evaluation window strictly after the previously evaluated dataset boundary. Do not use candles from the historical train/validation/OOS period as forward outcomes.
3. Each observation cycle may process only fully closed candles whose close timestamp is no later than the cycle's captured UTC cutoff. Persist that cutoff and the exact candle timestamps/hashes used.
4. For each candidate, construct strategy context only from candles available at its signal close. Entry evidence may use only the first subsequently observable price (the next bar open, matching the existing replay convention); never use the signal candle close as both confirmation and live-price evidence.
5. Evaluate B and D on the identical candle snapshot and candidate schedule. Keep independent cooldown state for each variant, as in the frozen D definition.
6. Once an observation has been written, it is immutable. Corrections create a superseding record with a reason and preserve the original.

## Append-only event ledger

Each event must include:
- schema version, unique event ID, UTC observed-at time, signal candle open/close timestamps;
- symbol, USD-M market, timeframe, direction, scanner role, classified regime;
- variant B or D and frozen configuration/source hashes;
- decision state (READY, WAITING/NEAR_READY, rejected, expired, invalidated, filtered by D, or no-entry);
- entry zone, stop, target, risk/reward, readiness/quality fields where present;
- explicit rejection/filter reason and cooldown state;
- hashes of all input candle ranges and any public order-flow inputs;
- data-source coverage, missing-archive status, and processing run ID.

Do not persist secrets or account identifiers. Do not silently drop malformed or incomplete events.

## Outcome maturity and execution model

- Use the existing simulate_trade_path execution semantics, unchanged, for READY candidates only. Preserve the same max-bars horizon and stop/target precedence as the frozen baseline.
- A candidate is not decisive until its evaluation horizon has fully elapsed or a stop/target exit is unambiguously reached. Mark unresolved positions as pending, not wins/losses.
- Store gross and net outcomes separately, including entry/exit prices, exit reason, bars held, fees, slippage, net basis points, R multiple, and drawdown contribution.
- Resolve overlapping candidates only according to the frozen per-variant cooldown rule. Never use future information to decide whether a candidate was eligible at its signal time.
- A D-filtered candidate remains in the ledger with its counterfactual B/D eligibility and filter reason; it is not counted as a D trade.

## Metrics and decision gate

Report B and D separately, and compare them on matched windows:
- decisive trade count and pending count;
- total and mean net bps, net-bps expectancy, net-bps profit factor;
- R expectancy and R-based profit factor, clearly labeled as different units;
- win/loss counts, drawdown, average bars held, and cost totals;
- eligible, rejected, expired, invalidated, filtered, and no-entry event counts;
- confidence intervals and per-symbol/timeframe/regime breakdowns.

Never compare R metrics to bps metrics as if they were the same unit.

Minimum screening gate: at least 100 decisive trades overall and at least 30 decisive trades in the untouched evaluation window; positive net-bps expectancy and net-bps PF greater than 1 after costs; and no material drawdown deterioration versus B. If the sample is below either count threshold, label the result INCONCLUSIVE. Passing these screening thresholds is not a guarantee of future profitability.

## Storage and reproducibility requirement

The event ledger must be durable across independent workflow runs, append-only, versioned, and recoverable. Each run must verify the prior ledger checksum before appending and publish a manifest containing the ledger hash, data hashes, source SHA, run ID, and processed candle boundary. An ephemeral runner workspace or a single downloadable artifact is not a durable ledger. The storage mechanism must be explicitly tested for retention, concurrency/locking, recovery, and auditability before the forward window begins.

## Required automated tests before starting the window

- no-lookahead test: changing candles after a signal timestamp cannot change that signal's decision;
- identical-input test: B and D receive byte-identical candle snapshots;
- immutability test: prior ledger rows cannot be overwritten or silently deleted;
- resume test: interrupted runs resume without duplicate event IDs or skipped candle ranges;
- checksum test: altered input data fails closed;
- maturity test: pending outcomes are not counted as decisive;
- cost test: both sides' fees and slippage are applied exactly once;
- D-filter test: filtered events are recorded but never counted as D entries;
- timeout test: a run exceeding 120 minutes is marked failed/inconclusive and cannot publish a PASS;
- safety test: no private credentials, trading endpoints, Telegram send calls, or production writes are reachable.

## Promotion policy

No merge to the production branch, no VPS deployment, and no Telegram rollout based solely on this research workflow. Promotion requires a complete auditable forward report meeting the screening gate and a separate explicit production review. Until then, the existing production Holm remains unchanged.
