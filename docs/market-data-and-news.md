# Market data and news requirements

## Binance
- Public unauthenticated market-data endpoints only.
- Spot and USD-M Futures must be labeled separately.
- Respect exchange rate limits; handle HTTP 418/429 with backoff and cooldown.
- Normalize timestamps to UTC and validate candle shape, ordering, duplicates and OHLC consistency.
- Record data source, symbol, market type, interval, and retrieval time.

## FX and gold
- XAU/USD is the gold instrument in the FX scope; it is not PAXG/USDT.
- FX pairs and XAU/USD require a documented read-only quote/candle provider.
- A provider must expose timestamps, bid/ask and historical candles where possible.
- Never assume the MetaTrader5 Python package can connect to a native MT5 terminal on Ubuntu. Confirm provider architecture and operational limits before enabling a provider.
- Twelve Data is the initial optional read-only FX/XAU candle adapter. Its time-series API supports intraday intervals and OHLC values; XAU spot is listed in its precious-metals coverage. It is a market-data provider, not a broker.
- The API key is sent in the Authorization header and must be provisioned only on the VPS. It grants data access, not order execution.
- The default FX watchlist contains six major pairs plus XAU/USD and scans hourly across 15m/1h/4h. Confirm account plan symbol coverage, API credits and licensing before production use.
- Twelve Data is an aggregated feed and may differ from a user's MT5 broker quotes/spread. Signals must identify the provider and never imply broker-specific execution prices.
- If no provider key is configured, commands must clearly report unavailable data instead of inventing prices.

## News and economic events
- News items must carry source, publication timestamp, retrieval timestamp, affected instruments/currencies and source URL.
- Discard items older than 60 minutes for the real-time news overlay, while retaining older macro context separately and clearly labeled.
- Never synthesize headlines or event outcomes.
- For scheduled macro events, show the source's scheduled time and currency/instrument relevance.
- Treat headlines as context and risk modifiers, not directional instructions. Conflicting or unverified reports reduce confidence.

## News provider

- Finnhub is the optional read-only news adapter for the `crypto` and `forex` market-news categories.
- Authenticate with the `X-Finnhub-Token` HTTP header; never put the token in a URL or log it.
- Refresh the feed every 15 minutes by default and keep only articles published within the preceding 60 minutes.
- A headline is contextual evidence only. Do not infer price direction from headline sentiment alone.
- No API key means no news feed; reports must say that no verified fresh headlines are available rather than fabricate context.

## Fail-closed rules
- Reject stale, missing, malformed or contradictory data.
- No signal if the provider timestamp cannot be verified.
- No signal when price history is too short for the selected strategy.
- Do not combine spot and futures prices without explicit basis/funding context.
