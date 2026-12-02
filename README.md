# Holm

Holm is a read-only market analysis and alerting service focused exclusively on Binance USD-M perpetual Futures. It monitors public market data, evaluates technical and market-structure evidence, and sends informational alerts through Telegram.

## Hard safety boundary

Holm MUST NOT place, modify, or close orders; withdraw or transfer funds; or request trading permissions. Binance integration uses unauthenticated public USD-M Futures market-data endpoints only. Never provide Holm with API keys that have trading, withdrawal, or transfer permissions.

Signals are probabilistic analysis, not guarantees or personal financial advice. Missing, stale, malformed, or insufficient data must produce NO SIGNAL. Holm does not execute trades.

## Supported scope

- Binance USD-M perpetual Futures only (public market data).
- Timeframes: 15m, 1h, 4h, and 1d.
- Telegram: interactive analysis commands and automatic Futures alerts.
- Optional Finnhub crypto news; only headlines published within the previous 60 minutes are shown.
- Binance Spot, Forex, XAU/USD, Twelve Data, and MT5 are not part of the active application.
- No web dashboard.

## Development

Python 3.12+, install with pip install -e '.[dev]', run tests with pytest, start with holm.

Required runtime configuration is documented in .env.example. Secrets must be provisioned on the server, never committed.

## Deployment

See [docs/deployment.md](docs/deployment.md) for the gated, Holm-only VPS deployment and server operations. GitHub Actions deploys only the exact commit after Holm CI succeeds. Holm must never modify Atlas services, containers, volumes, or data.
