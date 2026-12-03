# Holm hybrid-scanner research plan

## Scope and safety boundary

This is a research-only branch based on `main` commit `2dec4b110c8fb25b5997e8e7942df030f911055a`. It must never be merged or deployed without a separate explicit user approval after numerical results are presented. The production branch and VPS are out of scope.

Holm remains Binance USD-M Futures public-data only and READ_ONLY. No API keys, private endpoints, order placement, cancellation, position changes, transfers, or withdrawals are introduced. All experimental alerts are simulated or written to research artifacts, never sent to production Telegram.

## Audit: actual current topology

The registry contains 16 logical roles, but only **9 scanner roles**:
- `major_liquidity`: one specialized scanner role.
- `high_volatility`: one specialized scanner role.
- `discovery_01` through `discovery_07`: seven rotating discovery scanner roles.

The other seven logical roles are not scanners:
- `coordinator`
- `trend_validator`, `ict_validator`, `risk_validator`
- `waiting_rechecker`
- `quality_monitor`
- `self_healing`

The seven discovery roles are currently assigned individual symbols by a modulo label within each batch. They are not seven permanently running processes. All 9 scanner roles share one process, one Binance public client and one request semaphore. The default batch and worker cap are both 15; the universe is capped at 30 eligible markets. The 12-second setting is a per-symbol timeout, not a fixed delay.

## Existing analytical coverage and gaps

Current candle analysis already contains:
- moving-average alignment, recent-range breakout, swing HH/HL and LH/LL structure;
- volume expansion;
- possible liquidity sweep/reclaim;
- FVG evidence, directional unfilled FVG and a basic order-block candidate;
- independent 15m, 1h, 4h and 1d analysis;
- ATR-based conditional FVG-retest plan geometry and minimum 1.5R validation.

It does **not** yet provide a complete, separately testable implementation of Wyckoff phases/events, explicit BOS/CHoCH state transitions, supply/demand zones, support/resistance clustering, Fibonacci confluence, volume profile, trade-level order-flow delta, VWAP, momentum divergence, or adaptive market-regime weights.

The current three validators mostly count/inspect evidence; they do not constitute independent strategy engines. The current `Analysis.score` is a fixed additive heuristic and mixes several correlated observations. The current performance database stores reported plan levels and later outcomes, but not the complete point-in-time market snapshots needed to replay A/B/C fairly. It currently supports win/loss/ambiguous/no-entry/no-exit review, not net-of-cost Profit Factor, Expectancy or Maximum Drawdown.

The baseline public client fetches OHLCV klines and last price. The research branch adds candidate-only public aggregate-trade enrichment for the latest closed 15m bar. Binance documents `GET /fapi/v1/aggTrades` at IP weight 20 per request, with a maximum 1000 trades per page, a query window shorter than one hour and a 48-hour recent-history limit. The experimental client uses a shared per-cycle weight budget, bounded pagination and abstains if it cannot prove the requested window complete. Candle-derived VWAP/volume profile remain labeled estimates; trade VWAP, signed aggressor delta and POC are only used when complete aggregate-trade data are available. [Binance USD-M Futures market-data API](https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data). Historical USD-M klines and aggTrades are also available from [Binance Public Data](https://github.com/binance/binance-public-data); the collector verifies the archive SHA-256 checksum before accepting each monthly file.

## Target architecture

### Scanner roles

Retain the existing 9 scanner roles, not 15 scanners:
1. Major-liquidity scanner.
2. High-volatility scanner.
3–9. Seven discovery scanners.

Every scanner calls the same versioned hybrid strategy library against an immutable, timestamped market snapshot for its assigned symbols. Specialization changes universe ranking and regime priors only; it must not remove strategy coverage. A symbol is assigned to one stable discovery shard using a deterministic hash; major-liquidity and high-volatility priorities override that shard for the relevant scan cycle. A symbol/timeframe/candle-close key is assigned to exactly one scanner in a cycle. Repeated analysis is allowed only for a changed closed candle, an explicit waiting-setup recheck, or a documented data refresh.

### Shared data and resource controls

- One coordinator owns cycle IDs, symbol assignment, deduplication and result acceptance.
- One shared public-data client/cache and global weighted request budget serve all scanners.
- Cache key: venue, symbol, interval, candle close timestamp and data type.
- Snapshot schema includes source, exchange timestamp, receive timestamp, freshness, completeness and quality flags.
- Candle indicators are computed once per snapshot and reused by all strategy modules.
- Aggregate trades are candidate-triggered, not fetched for every market. The initial experimental per-cycle IP-weight budget is 100 (at most five single-page weight-20 requests; pagination consumes additional budget). If unavailable, incomplete or over budget, trade-level order-flow strategies abstain rather than inventing a signal.
- Keep a bounded worker pool and explicit CPU/memory/request budgets. Measure actual VPS capacity before changing production concurrency. No unbounded task-per-market fan-out.
- The 12-second target is a measured per-symbol completion objective/deadline, never an artificial sleep. Record p50/p95/p99 and timeout rates.

### Hybrid strategy library

Each scanner uses all applicable modules:
- ICT/SMC: FVG, order blocks, liquidity pools/sweeps and displacement.
- Wyckoff: accumulation/distribution, spring/upthrust, SOS/SOW, with phase-confidence and invalidation.
- Structure: confirmed swing structure, BOS and CHoCH.
- Supply/demand zones and support/resistance clusters.
- Fibonacci retracement/extension confluence.
- Volume profile (candle approximation initially; trade-derived only when data supports it).
- VWAP (trade VWAP when aggregate trades are present; otherwise explicitly labeled candle approximation).
- Order flow (signed aggregate-trade delta only when trade data are present; never infer true bid/ask delta from OHLCV).
- Momentum and divergence with non-repainting pivot confirmation.
- Volatility/ATR regime.
- Multi-timeframe context on 15m, 1h, 4h and 1d, preserving independently valid timeframe opportunities.

Each module returns a typed evidence record: strategy/version, direction, strength, confidence, source fields, timeframe, observed-at/candle-close time, invalidation, data quality and correlation-family ID. It must not send alerts or construct an execution instruction.

### Adaptive quality score and conflict handling

Keep two scores separate:
- **Readiness Score** remains the existing entry-condition completion measure and is not a win-probability estimate.
- **Adaptive Quality Score** estimates the quality/independence of evidence and regime fit; it never substitutes for readiness.

Use regime detection (bull, bear, range, high volatility, low liquidity, accumulation/distribution) to select documented weight profiles. Normalize and cap each correlated evidence family so, for example, MA alignment, breakout and momentum cannot be counted as three independent full votes. Use ablation and correlation analysis to calibrate weights only on training windows, then freeze them for out-of-sample tests.

Hard conflicts are explicit states, not score deductions: strong opposing directional evidence within the same symbol/timeframe, invalid/stale data, invalid plan geometry, or a hard risk rule blocks a READY classification. Different timeframes may continue to show independent opportunities as in the current product behavior. The coordinator deduplicates only the same symbol + timeframe + direction + setup-zone/version identity; it does not collapse distinct timeframe setups.

### 90/100 near-ready notification

Add a separate `NEAR_READY` proximity measure; do not rewrite the existing Readiness Score. The experimental proximity score is 100 when all four soft checks pass and decreases by 5 points per missing soft check, so 90/100 means exactly two soft checks remain incomplete. Only allow the research/notification state when all hard safety/data/plan checks pass. It must:
- be labeled clearly as “near-ready — not an entry confirmation”;
- list the exact missing condition(s), current price and snapshot time;
- never be recorded as a completed READY trade or used to bypass READY/HIGH thresholds;
- never be sent when data is stale/missing, plan geometry is invalid, risk/reward is below the existing 1.5R floor, or a hard directional conflict exists;
- have separate deduplication and performance accounting.
The existing Readiness Score, READY/HIGH thresholds and 100/100 confirmed-entry path remain unchanged. The 90-point proximity measure is displayed separately and cannot create a READY trade or enter the primary A/B/C trade metrics.

## A/B/C experiment design

The isolated branch now contains:
- `scripts/collect_research_data.py`: checksum-verifies Binance Vision monthly USD-M Futures kline and aggTrades archives, stores compact gzip datasets and a manifest, and aggregates trade flow into 15m bars to avoid retaining raw trade files.
- `scripts/run_abcs_research.py`: replays A/B/C on the same closed-candle snapshots, applies conservative fill ordering and fee/slippage assumptions, reports metrics by timeframe/regime/scanner/strategy, and separates near-ready counts from completed trade outcomes.
- `src/holm/research.py`: contains the trade simulator, A/B/C candidate builder, and net performance metrics.

All variants receive the exact same immutable historical snapshots, symbol universe, candle-close times, execution assumptions and walk-forward splits.

- **A — Baseline:** current main-branch analyzer and current entry/READY gates, frozen as the control.
- **B — Hybrid scanners:** all 9 scanner roles use the complete hybrid strategy library, with fixed pre-registered weights and explicit conflict handling; no adaptive weight changes.
- **C — Full hybrid:** B plus regime-aware adaptive weights, correlation-family caps, coordinator-level deduplication/conflict arbitration and separate Adaptive Quality Score.

Readiness/READY/HIGH gates remain fixed for A/B/C. The new >=90 near-ready notification is evaluated as a separate secondary outcome so it cannot inflate trade metrics or contaminate the baseline comparison.

### Data and backtest integrity

The current SQLite reports are insufficient for a complete historical A/B/C replay because raw point-in-time candle snapshots and feature inputs are not stored. Build a versioned public Binance USD-M historical dataset/cache first. Do not claim measured performance until data coverage, timestamps and gaps are reported.

- No look-ahead: use only candles fully closed at decision time; pivots and divergence require right-side confirmation.
- Split chronologically into train, validation and untouched out-of-sample windows; use walk-forward evaluation and report each split separately.
- Simulate entry at the first eligible post-signal touch using a conservative fill rule. If entry and stop/target ordering is unknowable from OHLC, assume the adverse outcome or mark it ambiguous; never choose the favorable ordering.
- Deduct entry and exit taker fees plus slippage. Record the exact assumed fee/slippage schedule and run sensitivity scenarios. Do not imply these are the user's actual exchange fees.
- Track no-entry, ambiguous, timeout, stale-data and invalidated setups separately.
- Report Win Rate, Profit Factor, net Expectancy in R and bps, Maximum Drawdown, false-positive rate, trade count, exposure/time-in-market and outcomes by market regime, timeframe, scanner and strategy.
- Report confidence intervals and minimum sample sizes; no strategy is promoted on a tiny sample.
- Run low-cost, base-cost and stressed fee/slippage sensitivity on the same generated signals.
- The hybrid evaluator exposes per-strategy and per-family enable filters for isolated ablation. The full historical ablation matrix (each strategy alone, each family, and selected combinations) remains a required experiment before the final A/B/C report.

### Runtime and integration validation

Test:
- deterministic results from the same snapshot;
- symbol assignment uniqueness and rotation fairness;
- same-cycle deduplication and explicit recheck exceptions;
- contradictory BUY/SELL evidence and missing data behavior;
- cache hit rate and shared request-budget enforcement;
- API 418/429 cooldown behavior;
- bounded CPU, memory and concurrency under representative load;
- p50/p95/p99 analysis latency and proportion completed within 12 seconds;
- READ_ONLY invariants and zero authenticated/private/order endpoints;
- Telegram separation: research runs never message production chats.

## Promotion gates

No merge, main-branch change, production Telegram notification change, or VPS deployment is authorized by this research task. Present code/test status, dataset coverage, A/B/C numerical tables, confidence intervals, resource measurements and known limitations for review. Wait for explicit approval before any merge or deployment.
