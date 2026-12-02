# Holm strategy research protocol

## Scope and safety
This is an isolated research workstream. It does not change the production scanner, Telegram delivery, database, deployment workflow, or trading permissions. Research uses public Binance USD-M Futures market data only. No API keys, private endpoints, orders, transfers, or live execution are permitted.

## Research questions
1. Does each candidate rule add measurable out-of-sample value over the current Holm baseline?
2. Which pairs of rules provide incremental value rather than duplicate correlated evidence?
3. Are results stable across symbols, timeframes, and trend/range/high-volatility regimes?
4. Does any apparent edge survive conservative trading costs and parameter sensitivity?

## Candidate families
- Existing Holm baseline: directional mean alignment, 19-candle close breakout, volume expansion, confirmed swing structure, liquidity sweep, displacement-qualified FVG, candidate order block.
- Trend following: separately specified trend filter, not silently counted as a second vote for the same mean-alignment feature.
- ICT/SMC components tested independently: confirmed liquidity sweep/reclaim, MSS/BOS, displacement-qualified FVG, candidate order block. Terms without an explicit executable rule are not test candidates.
- Volume Profile: POC/VAH/VAL. OHLCV-derived profiles must be labelled approximations; trade-level aggregate data is a separate variant.
- Breakout: close beyond a pre-defined range, with and without retest/volume filter.
- Mean reversion: pre-defined range/extension condition with a regime filter; trend periods reported separately.
- VWAP/anchored VWAP: explicit anchor and calculation window fixed before evaluation.
- Combinations: only compare combinations after standalone tests; measure incremental out-of-sample contribution and correlation/redundancy.

## Data and point-in-time rules
- Source: public Binance USD-M Futures endpoints only; eligible active crypto PERPETUAL contracts, never Spot, FX, or gold.
- Use closed candles only. Persist source timestamps, retrieval time, symbol, interval, and raw response checksum.
- Paginate historical klines with strict timestamp ordering, duplicate removal, gap detection, and OHLCV validation.
- Funding rates must be joined by their actual publication/effective timestamps. If historical funding is unavailable for a segment, mark it missing and do not silently assume zero.
- Spread and slippage are not available from candle OHLCV. Use conservative, explicit cost assumptions and sensitivity bands; do not present them as observed fills.
- Never use future candle values, future-confirmed pivots, or data that was unavailable at signal time. A swing pivot is usable only after its right-side confirmation bars have closed.
- If trade-level data is used for volume profile, keep it separate from the OHLCV approximation and record its coverage.

## Fair comparison
All strategies must share the same timestamped decision schedule, eligible universe, entry-fill convention, stop/target convention, maximum holding period, and cost model. A strategy may not receive a more favourable exit model than another. If a strategy requires a distinct exit rule, report it as a separate strategy package rather than attributing the result to its entry signal.

Signals are generated after a candle closes and can only fill on a later eligible candle. If entry and stop/target are both touched within one OHLC candle and order cannot be established, classify the result as ambiguous and exclude it from win/loss counts while reporting its frequency. No same-candle look-ahead fills.

## Evaluation design
- Chronological development / validation / untouched test partitions; never random-shuffle time series.
- Walk-forward evaluation with all thresholds frozen before each out-of-sample segment.
- Report trend, range, and high-volatility regimes separately, using a regime label calculated only from information available at the time.
- Require adequate sample size; low-count results are inconclusive, not successful.
- Include confidence intervals (block bootstrap where appropriate), parameter-neighbourhood sensitivity, and a multiple-testing warning for all strategy/combination searches.
- Keep a final untouched holdout that is opened only after the research choices are frozen.

## Required report
For every strategy and combination report: number of signals, number of filled entries, no-entry rate, wins/losses/ambiguous/unresolved, win rate, gross and net expectancy in R, profit factor, cumulative net return under stated sizing, maximum drawdown, average holding time, turnover, fees, slippage assumptions, funding contribution, and confidence intervals. Also report symbol/timeframe/regime breakdowns and the exact data window.

## Promotion gate
A candidate is not "good" merely because its win rate or in-sample profit is high. It must beat the unchanged baseline out of sample after costs, remain reasonably stable across periods and nearby parameters, have sufficient independent observations, and not rely on one symbol or one regime. Failed or inconclusive candidates remain excluded.

No research result authorizes a production merge or VPS deployment. Any future promotion requires a separate report and explicit user approval.
