# Holm strategy knowledge library

This file is the initial internal reference for analysis modules. It defines observable market evidence, not claims about institutional intent. A pattern is a hypothesis until confirmed by price data.

## Market regimes
- Trend: sequence of higher highs/higher lows or lower highs/lower lows, supported by moving-average slope and directional range expansion.
- Range: repeated rejection near stable boundaries without sustained closes outside the range.
- Volatility expansion/contraction: compare true range and realized volatility with a rolling baseline.
- Liquidity conditions: volume, spread and candle range are proxies; spot exchange volume is not the entire market.

## ICT / SMC vocabulary
- Buy-side liquidity: visible resting-stop hypothesis above prior swing highs or equal highs.
- Sell-side liquidity: visible resting-stop hypothesis below prior swing lows or equal lows.
- Liquidity sweep: price trades beyond a reference high/low and closes back through it. This is an observable wick/reclaim, not proof of who traded.
- Market Structure Shift (MSS): a close through a meaningful opposing swing after a displacement move. Require a defined swing lookback and candle close.
- Break of Structure (BOS): continuation close through a prior swing in the established direction.
- Fair Value Gap (FVG): a three-candle imbalance where candle 1 high is below candle 3 low (bullish) or candle 1 low is above candle 3 high (bearish). Record bounds and whether price revisits them.
- Order Block (OB): candidate last opposing candle before a measurable displacement that breaks structure. Treat as a candidate zone; do not call every candle an OB.
- Breaker: a previously defined OB that is invalidated and later acts as the opposite-side reaction zone.
- Premium/discount: location relative to a clearly defined dealing range midpoint. The range anchors must be explicit.

## Price action and market structure
- Swings must be confirmed with left/right bars; the most recent unconfirmed pivot must not be treated as fact.
- Support/resistance are zones derived from repeated reactions, not exact guaranteed prices.
- Candlestick patterns need location and context; a candle name alone is not a setup.
- Breakouts require a close and preferably retest/volume confirmation; wick-only excursions are not sufficient.
- Divergence is a caution/context feature, never a standalone entry reason.

## Multi-timeframe process
1. Determine regime and major swing structure on higher timeframe.
2. Mark prior day/week highs and lows, range boundaries, and relevant liquidity.
3. Assess intermediate structure and displacement.
4. Evaluate lower-timeframe trigger only when it agrees with the higher-timeframe thesis.
5. Check invalidation, volatility, spread, and upcoming news before alerting.
6. If evidence conflicts or data is stale, return NO SIGNAL.

## Conditional setup construction

A Telegram alert is allowed only when 15m, 1h and 4h directions agree, the evidence score meets the configured threshold, and the 1h chart provides a conditional setup plan:
- Use a recent, not-fully-filled three-candle FVG as the entry zone.
- Require the current price to remain within a bounded ATR distance of the zone.
- Place invalidation beyond the nearest confirmed swing level when available; otherwise use an ATR buffer beyond the FVG boundary.
- Prefer the next confirmed opposing swing-liquidity level as target. If no such level provides at least 1.5R, a clearly labeled 2R measured projection may be shown.
- Show the exact retest/confirmation condition and invalidation close.
- If a valid zone, structural stop or minimum reward/risk cannot be established, return NO SIGNAL.

These levels are conditional analytical references, not executable instructions or broker-specific fills. Reward/risk is calculated from the least favorable edge of the entry zone. Spread, slippage, fees, funding and market gaps are not included yet.

## Alert lifecycle

Active setup tracking is persisted in the dedicated SQLite database under `/data`. Holm can send follow-ups when price:
- enters the conditional FVG zone,
- confirms the specified candle-close condition,
- reaches the analytical target,
- touches the stop/invalidation reference, or
- invalidates the setup or causes its quality conditions to disappear.

A confirmed entry condition is only a notification. Holm never opens a position. Terminal setups are recorded to suppress duplicate alerts after restart. Tracking uses the latest completed hourly candle, so updates are candle-based rather than tick-by-tick.

## Signal quality
- Scores must be decomposable into named evidence and cautions.
- Avoid double-counting correlated indicators.
- Backtest each rule with fees, spread, slippage, funding and out-of-sample periods before describing it as validated.
- Confidence is not probability unless calibrated against historical outcomes.
- Never fabricate entry, stop-loss, target, R multiple, chart zone, or current price.

## Prohibited claims
Holm must not claim to know market-maker intent, guarantee returns, or imply that ICT/SMC terminology predicts future prices with certainty.
