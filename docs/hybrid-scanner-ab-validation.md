# Holm hybrid-scanner research plan

## Scope and safety boundary

This is a research-only branch based on `main` commit `2dec4b110c8fb25b5997e8e7942df030f911055a`. It must never be merged or deployed without a separate explicit user approval after numerical results are presented. The production branch and VPS are out of scope.

Holm remains Binance USD-M Futures public-data only and READ_ONLY. No API keys, private endpoints, order placement, cancellation, position changes, transfers, or withdrawals are introduced. All experimental alerts are simulated or written to research artifacts, never sent to production Telegram.

## Audit: actual current topology

The registry now contains **22 logical roles, including 15 scanner roles**:
- `major_liquidity`: one specialized role for established high-liquidity markets.
- `high_volatility`: one specialized role for the highest-volatility eligible markets.
- `discovery_01` through `discovery_13`: thirteen deterministic, balanced discovery shards.

The other seven logical roles are support/control roles, not scanners:
- `coordinator`
- `trend_validator`, `ict_validator`, `risk_validator`
- `waiting_rechecker`
- `quality_monitor`
- `self_healing`

The discovery allocator balances the currently eligible non-major/non-volatility universe across all 13 shards, assigns one market per available shard before filling spare slots, and rotates symbols within each shard across scan cycles. The default batch is 19 markets when the eligible universe permits it (up to four major, two high-volatility and thirteen discovery markets). The worker cap remains 15 concurrent analyses; the remaining batch tasks are bounded by the same queue/semaphore. All 15 scanner roles are logical task groups in one service process, sharing one Binance public client and one request semaphore; they are not 15 independent OS processes. The 12-second setting is a per-symbol analysis deadline, not a fixed delay.

## Existing analytical coverage and gaps

Current candle analysis already contains:
- moving-average alignment, recent-range breakout, swing HH/HL and LH/LL structure;
- volume expansion;
- possible liquidity sweep/reclaim;
- FVG evidence, directional unfilled FVG and a basic order-block candidate;
- independent 15m, 1h, 4h and 1d analysis;
- ATR-based conditional FVG-retest plan geometry and minimum 1.5R validation.

The research branch adds a typed experimental evidence layer for Wyckoff, BOS/CHoCH, supply/demand and support/resistance proxies, Fibonacci, volume-profile/VWAP proxies, trade-level delta/VWAP/POC when aggregate-trade data are complete, momentum/divergence and adaptive regime weights. These are heuristic research modules, not claims of a complete institutional-grade ICT/SMC engine; their predictive value must be judged by the measured validation results below.

The current three validators mostly count/inspect evidence; they do not constitute independent strategy engines. The current `Analysis.score` is a fixed additive heuristic and mixes several correlated observations. The current performance database stores reported plan levels and later outcomes, but not the complete point-in-time market snapshots needed to replay A/B/C fairly. It currently supports win/loss/ambiguous/no-entry/no-exit review, not net-of-cost Profit Factor, Expectancy or Maximum Drawdown.

The baseline public client fetches OHLCV klines and last price. The research branch adds candidate-only public aggregate-trade enrichment for the latest closed 15m bar. Binance documents `GET /fapi/v1/aggTrades` at IP weight 20 per request, with a maximum 1000 trades per page, a query window shorter than one hour and a 48-hour recent-history limit. The experimental client uses a shared per-cycle weight budget, bounded pagination and abstains if it cannot prove the requested window complete. Candle-derived VWAP/volume profile remain labeled estimates; trade VWAP, signed aggressor delta and POC are only used when complete aggregate-trade data are available. [Binance USD-M Futures market-data API](https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data). Historical USD-M klines and aggTrades are also available from [Binance Public Data](https://github.com/binance/binance-public-data); the collector verifies the archive SHA-256 checksum before accepting each monthly file.

## Target architecture

### Scanner roles

Use 15 coordinated logical scanner roles:
1. One major-liquidity scanner.
2. One high-volatility scanner.
3–15. Thirteen balanced discovery shards (`discovery_01` through `discovery_13`).

The 19-market default scan batch is sized to supply four priority major markets, two high-volatility markets and one market per discovery shard when the eligible universe supports that coverage. The service still caps active analyses at 15 concurrently; this is bounded async concurrency in one process, not proof of 15 CPU-parallel processes.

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

Keep the established **Readiness Score** unchanged. Add a separate `NEAR_READY` proximity score for the three soft candle checks: zone touch, close inside the entry zone, and directional candle close. The proximity score is 100 when all three pass, 95 when one is missing, and 90 when exactly two are missing. Three missing checks do not qualify. A closed candle, valid plan, live price inside the entry zone, valid directional stop/target geometry, and at least 1.5R at the live price are hard gates; failing any one produces no near-ready state.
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
- **B — Hybrid scanners:** all 15 scanner roles use the complete hybrid strategy library, with fixed pre-registered weights and explicit conflict handling; no adaptive weight changes.
- **C — Full hybrid:** B plus regime-aware adaptive weights, correlation-family caps, coordinator-level deduplication/conflict arbitration and separate Adaptive Quality Score.

Readiness/READY/HIGH gates remain fixed for A/B/C. The new >=90 near-ready notification is evaluated as a separate secondary outcome so it cannot inflate trade metrics or contaminate the baseline comparison.

### Data and backtest integrity

The production SQLite reports are still insufficient for a full point-in-time historical replay because raw market snapshots and feature inputs are not retained. The research branch therefore built a separate versioned Binance USD-M historical dataset; its six-month coverage, checksums and missing-archive count are summarized in the completed run below. Do not generalize this research cache into a claim that production now stores those historical snapshots.

- No look-ahead: use only candles fully closed at decision time; pivots and divergence require right-side confirmation.
- Split chronologically into train, validation and untouched out-of-sample windows; use walk-forward evaluation and report each split separately.
- Simulate entry at the first eligible post-signal touch using a conservative fill rule. If entry and stop/target ordering is unknowable from OHLC, assume the adverse outcome or mark it ambiguous; never choose the favorable ordering.
- Deduct entry and exit taker fees plus slippage. Record the exact assumed fee/slippage schedule and run sensitivity scenarios. Do not imply these are the user's actual exchange fees.
- Track no-entry, ambiguous, timeout, stale-data and invalidated setups separately.
- Report Win Rate, Profit Factor, net Expectancy in R and bps, Maximum Drawdown, false-positive rate, trade count, exposure/time-in-market and outcomes by market regime, timeframe, scanner and strategy.
- Report confidence intervals and minimum sample sizes; no strategy is promoted on a tiny sample.
- Run low-cost, base-cost and stressed fee/slippage sensitivity on the same generated signals.
- The hybrid evaluator exposes per-strategy and per-family enable filters for isolated ablation. The full historical ablation matrix (individual strategies, strategy families and selected two-family combinations) was executed in the completed report. Its results are summarized below; no isolated component met the promotion standard.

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

## Completed validation results — 2026-12-06

### Engineering validation

- CI on the current branch head passed **166 tests**, plus Ruff, deployment-script syntax, Docker Compose validation and Docker image build: [CI run](https://github.com/mafinom88-glitch/Holm/actions/runs/47572440773).
- The isolated VPS runtime probe completed **57/57 analyses** over three 19-market cycles. Peak concurrency was 15; all 15 scanner roles were exercised; there were zero failed analyses or timeouts. Latency was p50 2.955s, p95 4.188s and maximum 5.253s; peak RSS was about 160 MiB: [VPS runtime run](https://github.com/mafinom88-glitch/Holm/actions/runs/47572435923).
- This probe was read-only, used public market data and did not send Telegram messages or alter/restart the production service. A separate regression test verifies that an in-zone READY signal is sent once, unchanged duplicates are suppressed and a changed setup fingerprint can be sent again. The probe itself is not proof of real Telegram delivery.

### Corrected historical A/B/C replay

[Completed workflow run](https://github.com/mafinom88-glitch/Holm/actions/runs/47571861439) · [downloadable report artifact](https://github.com/mafinom88-glitch/Holm/actions/runs/47571861439/artifacts/15959221108)

- Completed successfully in approximately **1 hour 56 minutes**, within the 120-minute limit.
- Dataset: Binance USD-M Futures, 20 symbols, 15m/1h/4h/1d, June–November 2026. All downloaded monthly archives passed checksum verification; the manifest lists no missing archives. Cost assumptions: 5 bps fee per side and 3 bps slippage per side.
- Full-period metrics (net of the stated simulated costs):

| Variant | Decisive trades | Wins / losses | Win rate | Expectancy | Profit factor | Max drawdown |
|---|---:|---:|---:|---:|---:|---:|
| A — baseline | 2 | 0 / 2 | 0.00% | -1.24506R | 0.0000 | 2.48% |
| B — fixed hybrid | 56 | 24 / 32 | 42.86% | +0.28265R | 1.4416 | 6.80% |
| C — adaptive hybrid | 58 | 22 / 36 | 37.93% | +0.09728R | 1.1398 | 12.11% |

- The decisive chronological validation window did **not** confirm either hybrid: B recorded 13 trades (4 wins, 9 losses), expectancy -0.11325R and profit factor 0.8498; C recorded 13 trades (4 wins, 9 losses), expectancy -0.11931R and profit factor 0.8430.
- The untouched out-of-sample window contained only **2 trades per hybrid variant**: B won 2/2; C won 1/2. This sample is far too small to establish a repeatable edge. The positive full-period averages are therefore not sufficient grounds for deployment.
- The 41 individual/family/combination ablations mostly showed negative net expectancy, including the frequently triggered SMC, momentum, structure and order-flow components. Wyckoff was less weak in some slices but remained negative in its OOS window; no isolated module showed robust positive performance across both validation and OOS.
- NEAR_READY stayed separate from completed trades: 6 B and 5 C observations later reached READY, while 118 B and 102 C observations expired or were invalidated. It did not bypass the existing entry-readiness gate.

### Decision

**Performance promotion gate: NOT MET.** The engineering and runtime tests passed, but the corrected historical evidence does not establish that B or C is profitable out of sample. B outperformed C on the full-period metrics, but both variants were negative in validation and had only two OOS trades. Keep this branch research-only, draft and unmerged. Do not weaken READY/HIGH gates, do not treat quality/readiness scores as win probabilities, and do not deploy this experimental strategy to the live Holm service.

## Promotion gates

No merge, main-branch change, production Telegram notification change, or VPS deployment is authorized by this research task. Present code/test status, dataset coverage, A/B/C numerical tables, confidence intervals, resource measurements and known limitations for review. Wait for explicit approval before any merge or deployment.

## Diagnostic follow-up — 2026-12-06

The first report's aggregate breakdown suggests where to investigate, but it must not be used as a post-hoc production filter. For fixed-weight B, the full-period slices were:

| Slice | Decisive trades | Wins / losses | Expectancy | Profit factor |
|---|---:|---:|---:|---:|
| 15m | 41 | 17 / 24 | +0.18507R | 1.2741 |
| 1h | 8 | 6 / 2 | +1.46451R | 6.7459 |
| 4h | 5 | 1 / 4 | -0.29089R | 0.6450 |
| 1d | 2 | 0 / 2 | -1.01072R | 0.0000 |
| Bull regime | 27 | 13 / 14 | +0.39817R | 1.6510 |
| High-volatility regime | 18 | 5 / 13 | -0.21013R | 0.7275 |
| Range regime | 10 | 6 / 4 | +0.98871R | 3.2379 |

These are full-period aggregates and contain training, validation and OOS observations together. They are descriptive only; the 1h/range samples are small, and they do not justify disabling an entire timeframe or regime. The chronological validation result remains the blocking evidence: 13 B trades, 4 wins and 9 losses, -0.11325R expectancy and 0.8498 profit factor.

The research replay now stores each trade's signal quality score, entry readiness score and plan R/R alongside its outcome.

### Research-only variant D hypothesis

The split-specific diagnostics show that the high-volatility regime was weak in the training window for both hybrid variants (B: 4 wins / 9 losses, -0.11658R expectancy, PF 0.8419; C: 3 wins / 9 losses, -0.34858R, PF 0.5636). This supports testing one predeclared hypothesis, not accepting a production filter.

Variant **D** is a fixed-weight B signal stream with an independent cooldown that abstains when the signal's classified regime is `high_volatility`. It does not alter signal generation, score thresholds, readiness, plan construction or any production code. Filtered observations do not consume D's cooldown, so the next eligible D signal can still be evaluated.

The hypothesis must be judged on the untouched validation split first and then on a materially larger independent OOS sample. A positive validation result with the current two-trade OOS sample is still insufficient for promotion. D is not a live strategy and this change does not authorize merge or deployment. Its next report adds:
- timeframe, regime, scanner and symbol metrics separately inside train, validation and OOS windows;
- sensitivity tables at quality-score cutoffs 75, 80, 85 and 90 inside each chronological split;
- an explicit warning that quality score is not calibrated win probability.

This is a measurement improvement, not a strategy-performance fix. It does not change production signal gates, and the score-cutoff sweep only filters already generated READY trades for research comparison. No timeframe or market-regime filter is accepted unless it is selected without peeking at validation/OOS and then passes a fresh independent test. The next research artifact must be reviewed before any strategy change is proposed for production.



### Metric-unit clarification (run #81 follow-up)

The report's legacy `profit_factor` is calculated from net R values, while `expectancy_net_bps` is calculated from equal-notional net basis-point returns. These are different weighting conventions and must not be read as interchangeable. The research report now explicitly labels the legacy field as `profit_factor_unit: R` and adds `profit_factor_net_bps` plus `total_net_bps`. This prevents a positive risk-normalized PF from obscuring a negative average/equal-notional return. For run #81 D validation, the 8 trades had +0.09930R expectancy but -69.45 bps average and -555.598 bps total; therefore the validation result is not positive under equal-notional returns. This reporting correction does not change any signal, entry, exit, strategy or production behavior.
