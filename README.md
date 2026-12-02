# Holm

Holm is a read-only market analysis and alerting service for cryptocurrency, FX and spot gold (XAU/USD). It monitors public market data, evaluates transparent technical/market-structure evidence, and sends informational alerts through Telegram.

## Hard safety boundary

Holm MUST NOT place, modify, or close orders; withdraw or transfer funds; or request trading/withdrawal permissions. Binance integration uses public market-data endpoints only. Never provide Holm with trading-enabled API keys. FX/XAU data requires a configured read-only provider; MT5 terminal integration is not assumed to work natively on Linux.

Signals are probabilistic analysis, not guarantees or personal financial advice. Missing/stale data or insufficient evidence must produce NO SIGNAL.

## Supported scope

- Cryptocurrency: Binance Spot and Futures public market data.
- FX: configured read-only market-data provider (provider adapter is explicit).
- Gold: XAU/USD from the same read-only FX provider when available.
- Telegram: interactive analysis commands and automatic alerts.
- No web dashboard.

## Development

Python 3.12+, install with `pip install -e '.[dev]'`, run tests with `pytest`, start with `holm`.

Required runtime configuration is documented in `.env.example`. Secrets must be provisioned on the server, never committed.

## Deployment

See [docs/deployment.md](docs/deployment.md) for the gated, Holm-only VPS deployment and server operations. This repository currently has its deployment gate enabled; GitHub Actions deploys only the exact commit after Holm CI succeeds. Initial setup still requires dedicated SSH secrets, verified host keys, and the server-side `.env`. Holm must never modify Atlas services, containers, volumes, or data.
