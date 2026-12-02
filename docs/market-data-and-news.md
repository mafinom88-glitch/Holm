# Market data and news requirements

## Binance USD-M Futures only
- Use unauthenticated public USD-M Futures endpoints only.
- Discover active TRADING PERPETUAL contracts quoted in USDT or USDC.
- Exclude fiat bases and known tokenized equity/index symbols; this is not an equities scanner.
- Respect exchange rate limits; handle HTTP 418/429 with backoff and shared cooldown.
- Normalize timestamps to UTC and validate candle shape, ordering, duplicates, and OHLC consistency.
- Keep Spot, Forex, XAU/USD, Twelve Data, and MT5 outside the active runtime.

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
- No Spot/Futures or cross-venue price mixing.
