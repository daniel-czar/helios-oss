# Provenance

Was Helios a real, operating system? Yes. It was built solo over ~13 months,
alongside a full-time role. It ran live on Solana mainnet as a proprietary
trading system, with real trades held to shakedown volume, and was suspended
deliberately. Its source was published later.

This page lists what ran and makes no performance or profitability claim.
The README's [Research result](README.md#research-result) covers what the
research found.

## What ran

- **Data plane.** Wall-clock-aligned 15-second collection cycles, over
  WebSocket and HTTP RPC through Helius, from pool inception. Collection ran
  continuously for multi-week windows between April and June 2026 and covered
  tens of thousands of pool launches.
- **Service topology.** The three services in this repository (data
  pipeline, prediction, trading) were deployed and supervised on Render, with
  PostgreSQL as the transactional message bus, Prometheus metrics and
  Telegram alerting.
- **Trade execution.** The direct-AMM path builds and signs transactions
  against the AMM programs, with no aggregator on the hot path. It was
  deployed and verified with real on-chain trades, held to shakedown volume
  while the research verdict was still open. Transaction signatures are
  available on request in diligence contexts.

## Why it stopped

Once the research programme reached its verdict, the paid infrastructure was
switched off to save cost. Production endpoints named in the configs are
therefore unreachable, which is expected.
