# Holm strategy research runbook

## Safety and scope

Run only from the isolated `strategy/research-harness` branch. The runner uses public Binance USD-M Futures endpoints and does not accept API keys, call private endpoints, submit orders, or interact with the production bot. It does not deploy to the VPS.

## Included standalone candidates

- `holm_baseline`: the production `analyze_candles` decision rule applied only to candles available at each historical decision time.
- `trend_following`: 20/50 simple-mean alignment.
- `breakout`: close beyond the preceding 20-candle high/low.
- `breakout_volume`: the same breakout with a 1.5x volume filter.
- `mean_reversion_range`: two-standard-deviation extension, disabled when the trend filter is active.
- `liquidity_sweep_reclaim`: sweep and close back through the preceding 10-candle boundary.
- `displacement_fvg`: three-candle gap with a displacement-sized middle candle.
- `vwap_reclaim_ohlcv`: rolling 24-candle VWAP cross, approximated from OHLCV.
- `volume_profile_ohlcv_approx`: 24-bin typical-price/volume histogram. This is explicitly an OHLCV approximation, not trade-level Volume Profile.

These are separate hypotheses. A component is not treated as proof of a full ICT/SMC strategy, and no combination is promoted before standalone comparison.

## Reproducible run

Example: BTC, ETH and SOL hourly USD-M Futures from 2024-01-01 through 2026-12-01 UTC.

```bash
python scripts/run_strategy_research.py \
  --symbols BTCUSDT,ETHUSDT,SOLUSDT \
  --interval 1h \
  --start-ms 1704067200000 \
  --end-ms 1796083200000 \
  --cache-dir .research-cache \
  --output reports/strategy-research.json
```

The runner downloads closed klines and timestamped funding records, records SHA-256 checksums, reports internal candle gaps, and refuses to score a symbol with gaps or missing funding history. Raw cache and reports are research artifacts, not production state.

## Fixed comparison rules

All candidates share:
- Signal calculated after a closed candle; entry no earlier than the next candle open.
- 1.5 ATR stop, 2R target, and maximum 24-candle holding period.
- Default cost assumptions of 5 bps fee and 3 bps slippage per side; these are assumptions, not observed fills.
- Funding charged/credited only at actual funding timestamps while a position is open.
- Same-bar stop/target collisions classified as ambiguous and excluded from wins/losses.

The first 70% of history is reserved as development context. The 70%-85% segment is the validation window. The final 15% is not passed into strategy evaluation and remains reserved as an untouched holdout. A candidate with fewer than 30 filled validation trades is marked inconclusive.

## Interpretation

The report's win rate, expectancy, and profit factor are descriptive estimates, not probabilities or guarantees. A high in-sample score, a low-count result, or a result dependent on one symbol is not a promotion case. Parameter sensitivity, confidence intervals, regime breakdowns, broader symbol coverage, and a separately authorized final-holdout review are still required before any recommendation to promote a strategy.

No output from this runner changes Telegram alerts, production strategy logic, READ_ONLY safety, `main`, or the VPS.
