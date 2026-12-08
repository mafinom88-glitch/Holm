# Holm

Holm is a read-only market analysis and alerting service focused exclusively on Binance USD-M perpetual Futures. It monitors public market data, evaluates technical and market-structure evidence, and sends informational alerts through Telegram.

## Hard safety boundary

Holm MUST NOT place, modify, or close orders; withdraw or transfer funds; or request trading permissions. Binance integration uses unauthenticated public USD-M Futures market-data endpoints only. Never provide Holm with API keys that have trading, withdrawal, or transfer permissions.

Signals are probabilistic analysis, not guarantees or personal financial advice. Missing, stale, malformed, or insufficient data must produce NO SIGNAL. Holm does not execute trades.

## Supported scope

- Binance USD-M perpetual Futures only (public market data).
- Timeframes: 15m, 1h, 4h, and 1d.
- Telegram: interactive analysis commands, automatic Futures alerts, and a `/engines` health report.
- Coordinated 22-role runtime: 15 scanner task groups (major liquidity, high volatility, and 13 discovery shards) plus 7 support/control roles.
- Up to 19 symbols selected per scan batch (4 major-liquidity, 2 high-volatility, 13 discovery); at most 15 analyses run concurrently in one process, each with a 12-second deadline and shared Binance API throttling.
- Optional Finnhub crypto news; only headlines published within the previous 60 minutes are shown.
- No web dashboard.

## Development

Python 3.12+, install with pip install -e '.[dev]', run tests with pytest, start with holm.

Required runtime configuration is documented in .env.example. Secrets must be provisioned on the server, never committed.

## Deployment

See [docs/engine-architecture.md](docs/engine-architecture.md) for engine roles and recovery boundaries. See [docs/deployment.md](docs/deployment.md) for the gated, Holm-only VPS deployment and server operations. GitHub Actions deploys only the exact commit after Holm CI succeeds. Holm must never modify Atlas services, containers, volumes, or data.
