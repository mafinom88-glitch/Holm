# Security policy

- Holm is a market-analysis and alerting system, not a broker or trading agent.
- Never add order placement, order cancellation, position closing, withdrawal, transfer, or account funding code.
- Binance data access must remain unauthenticated public market-data access. Never add trading or withdrawal API keys.
- Never commit tokens, API keys, passwords, private keys, or production environment files.
- Restrict Telegram access with an explicit chat ID allowlist.
- Treat external market/news data as untrusted input.
- Fail closed on missing, stale, malformed, or contradictory market data.
- FX/XAU data must use a documented read-only provider; do not assume MT5 terminal works natively on Linux.
