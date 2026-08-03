# Provenance — was this real?

A fair question for any published trading-adjacent codebase. Short answer:
yes — this system was built solo over ~13 months, alongside a full-time
role, ran live against Solana mainnet, and executed real on-chain trades
before being deliberately suspended.

## What ran, verifiably

- **Live data plane.** Wall-clock-aligned 15-second collection cycles
  (WebSocket + HTTP RPC via Helius) from pool inception, sustained over
  multi-week continuous collection windows (April–June 2026) covering tens
  of thousands of pool launches.
- **Full service topology in production.** The three services in this
  repository — data pipeline, prediction, trading — deployed and supervised
  on Render, with PostgreSQL as the transactional message bus, Prometheus
  metrics, and Telegram operational alerting.
- **Real trade execution.** The direct-AMM execution path (transaction
  building and signing against AMM programs, no aggregator on the hot path)
  was deployed and verified with real on-chain trades — deliberately kept
  to a small shakedown volume while the research verdict was still open.
  Transaction signatures are available on request in diligence contexts.
- **Deliberate suspension.** After the research programme reached its
  documented verdict (see "What this is not" in the README), paid
  infrastructure was switched off as a cost decision. Unreachable
  production endpoints referenced in configs are expected, not bit-rot.

## What this page is not

No performance claim, no profitability claim, and no invitation to run this
software against live funds. The point is narrower: this codebase is the
artifact of a system that actually operated end-to-end — not a portfolio
mock-up.
