# Holm strategy knowledge library

This document describes the analytical concepts and the current runtime behavior. It defines observable market evidence, not claims about institutional intent. A pattern is a hypothesis until confirmed by price data.

## Market regimes
- Trend: sequence of higher highs/higher lows or lower highs/lower lows, supported by moving-average slope and directional range expansion.
- Range: repeated rejection near stable boundaries without sustained closes outside the range.
- Volatility expansion/contraction: compare true range and realized volatility with a rolling baseline.
- Liquidity conditions: volume, spread and candle range are proxies; USD-M Futures contract volume is not the entire crypto market.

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

## Multi-timeframe runtime behavior

Holm evaluates four Futures candle intervals independently: 15m, 1h, 4h and 1d. Each interval receives its own closed-candle data validation, directional analysis, evidence score and conditional setup evaluation.

- A timeframe can produce a BUY candidate, a SELL candidate, or NO SIGNAL independently of the other intervals.
- Holm does not require 15m, 1h and 4h to agree before showing a timeframe-specific candidate. An opposing signal on another interval is retained and reported as a conflict/caution, not silently discarded.
- Each timeframe's entry zone, stop, target, invalidation and reward/risk are derived from that timeframe's own candle history. A plan is withheld if a defensible unfilled FVG retest zone and minimum 1.5R plan cannot be built.
- Missing, stale, malformed or insufficient candle data invalidates that interval only; it must not be represented as a valid confirmation from another interval.
- The combined report status means at least one interval has a complete candidate. It is not a consensus direction. The combined score is an aggregate display metric, not a calibrated probability or a substitute for reading each timeframe section.
- The 1h plan may be exposed as the top-level summary plan for compatibility, while the per-timeframe report remains the authoritative place to inspect each interval's own plan.

This design intentionally preserves potentially opposing timeframe opportunities so the reader can see both the shorter-term move and the higher-timeframe context. A conflict is material risk context: do not interpret one interval's candidate as confirmation from the others.

## Conditional setup construction

For each timeframe independently, a candidate plan requires:
- A recent, not-fully-filled three-candle FVG as the entry zone.
- Current price within a bounded ATR distance of the zone.
- Invalidation beyond the nearest confirmed swing level when available; otherwise an ATR buffer beyond the FVG boundary.
- Prefer the next confirmed opposing swing-liquidity level as target. If no such level provides at least 1.5R, a clearly labeled 2R measured projection may be shown.
- The exact retest/confirmation condition and invalidation close.
- If a valid zone, structural stop or minimum reward/risk cannot be established, return NO SIGNAL for that timeframe.

These levels are conditional analytical references, not executable instructions or broker-specific fills. Spread, slippage, fees, funding and market gaps are not included yet.

## Signal quality
- Scores must be decomposable into named evidence and cautions.
- Avoid double-counting correlated indicators.
- Backtest each rule with fees, spread, slippage, funding and out-of-sample periods before describing it as validated.
- Confidence is not probability unless calibrated against historical outcomes.
- Never fabricate entry, stop-loss, target, R multiple, chart zone, or current price.
- A score such as 80/100 is an evidence score, not an 80% win probability.

## Prohibited claims
Holm must not claim to know market-maker intent, guarantee returns, or imply that ICT/SMC terminology predicts future prices with certainty.
