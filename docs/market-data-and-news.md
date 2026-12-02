# Market data and news requirements

## Binance USD-M Futures only
- Use unauthenticated public USD-M Futures endpoints only.
- Discover active TRADING PERPETUAL contracts quoted in USDT or USDC.
- Exclude fiat bases and known tokenized equity/index symbols; this is not an equities scanner.
- Respect exchange rate limits; handle HTTP 418/429 with backoff and shared cooldown.
- Normalize timestamps to UTC and validate candle shape, ordering, duplicates, and OHLC consistency.

## News
- Finnhub is an optional read-only crypto-news adapter.
- Authenticate with the X-Finnhub-Token HTTP header; never put the token in a URL or log it.
- Refresh the feed every 15 minutes by default and keep only articles published within the preceding 60 minutes.
- A headline is contextual evidence only. Do not infer price direction from headline sentiment alone.
- No API key means no news feed; reports must say that no verified fresh headlines are available rather than fabricate context.

## Fail-closed rules
- Reject stale, missing, malformed, or contradictory data.
- No signal if the provider timestamp cannot be verified.
- No signal when price history is too short for the selected strategy.


## Scan priority for established crypto assets
- Scan priority is curated, not a live market-cap ranking. BTC, ETH, BNB, SOL and XRP lead the priority tier, followed by other established assets.
- A priority symbol is scanned only if Binance exchangeInfo confirms an active USD-M PERPETUAL contract quoted in USDT or USDC.
- Priority never overrides candle freshness, OHLCV validation, analysis score, setup-plan, or risk/reward requirements.
- The rotating batch continues to cover the wider eligible Futures universe; smaller contracts are not permanently excluded.
- Do not describe this curated priority list as proof of market capitalization or exchange endorsement.
