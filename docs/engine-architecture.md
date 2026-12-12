# Holm coordinated engine architecture

Holm remains a Binance USD-M Futures public-market-data analyst. The engine architecture does not add Spot, Forex, MT5, private Binance endpoints, order execution, transfers, or withdrawals.

## Engine topology

There are 22 logical roles coordinated in one application process: 15 scanner task groups and 7 support/control roles. The scanner task groups are not 15 separate operating-system processes.

### Scanner roles

1. **Major-liquidity scanner** — reserves up to four scan slots for eligible established major assets. Binance exchange metadata, listing-age and turnover filters remain authoritative.
2. **High-volatility scanner** — reserves up to two slots for eligible markets ranked by the 24-hour high-low price range as a percentage of last price. It never bypasses the liquidity or listing-age filters.
3–15. **Thirteen discovery shards** (`discovery_01` through `discovery_13`) — deterministically balance the remaining eligible USD-M perpetual universe, select one market per shard before filling spare slots, and rotate symbol selection across cycles.

### Support and control roles

16. **Coordinator** — owns scan-cycle synchronization, state persistence, validation pipeline and the single alert-dispatch path.
17. **Trend validator** — records directional evidence across the independently analyzed 15m, 1h, 4h and 1d frames. Opposing frames remain independently reportable.
18. **ICT validator** — records whether a candidate plan contains a valid selected FVG range.
19. **Risk validator** — records whether candidate entry geometry and planned risk/reward satisfy the existing minimum 1.5R geometry.
20. **Waiting rechecker** — re-analyzes persisted near-complete opportunities on each scan cycle.
21. **Quality monitor** — records scan result and delivery-pipeline activity. The central sender remains the only component allowed to deliver alerts.
22. **Self-healing engine** — detects stale scan cycles and performs a bounded retry only when no scan is running.

The three evidence validators are observability and cross-check stages. They do not weaken or replace the existing confirmed-entry gate. Alerts still require a complete entry-readiness score, a valid live-price entry, correct stop/target geometry and at least 1.5R.

## Work allocation and API protection

- Default scan batch: up to 19 unique eligible markets per cycle (four major, two high-volatility and thirteen discovery when available).
- Default maximum concurrent symbol analyses: 15.
- Per-symbol analysis deadline: 12 seconds. A timed-out symbol is recorded as a failed analysis and cannot create an alert.
- One shared Binance public client and one bounded request semaphore are used by all scanner engines.
- Major and high-volatility slots are selected from the same filtered Futures universe; the remaining discovery engines rotate through the rest.
- The 15 scanner task groups share one process, one public market-data client and a bounded worker pool capped at 15 active analyses. A single coordinator prevents overlapping scheduled scans. Waiting symbols are not re-analyzed twice in the same cycle.
- Binance 418/429 cooldown and retry handling remain in force.

The 12-second value is a deadline, not a promise that every market will return data within that time. A deadline failure is visible in engine metrics and is never treated as a valid analysis.

## Self-healing safety

Self-healing is deliberately conservative:

- It retries a stale scan only when the scan lock is free.
- It uses a maximum of three attempts and a 60-second minimum retry cooldown.
- It does not overlap an active scan.
- It does not edit source files, alter strategy thresholds, change credentials, or enable trading.
- It does not classify a data/API failure as a losing trade.
- If recovery attempts are exhausted, it logs that manual inspection is required.

Automated source-code repair is not enabled. Any future code patch must be proposed on a separate Git branch, pass CI and review, and deploy only through the existing successful-CI deployment gate.

## Operator visibility

- `/status` reports the READ_ONLY state, market scope, scan concurrency, analysis deadline and last scan error.
- `/engines` reports all 22 role statuses and their run, success, failure and processed-item counters.

## Rollout gates

The architecture must pass Ruff, the full pytest suite, deployment-script validation, Docker Compose validation and a Docker image build. Deployment remains restricted to a push to `main` after the same commit's CI test job succeeds and the existing `HOLM_DEPLOY_ENABLED=true` gate is enabled. The deployment workflow must report a healthy container before deployment is considered successful.
