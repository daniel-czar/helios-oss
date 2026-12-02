---
id: 1573a11808a84090
kind: kb
title: "SOL/USD Price Feed — Fallback Philosophy & System Behavior"
created: 2025-01-20
updated: 2026-12-01
domain: technical
subsystem: pricing_and_liquidity
doc_role: concept
canon_status: current
summary: "Why the SOL/USD feed returns `None` rather than degraded fallbacks: fail-safe alignment with Helios's high-risk strategy."
tags: [pricing, oracle, sol, fallback, fail-safe, philosophy]
projects: [project_helios]
code_paths:
  - helios/pricing/
anchors:
  - id: 1573a11808a84090-CQ
    key: core-question
    heading: "Where should the system fail?"
  - id: 1573a11808a84090-INV
    key: invariants
    heading: "Strategy invariants"
---

# SOL/USD fallback philosophy

When price data is unavailable, the SOL/USD feed returns `None` instead of a
degraded fallback. Each service then fails safe on its own terms, which fits
the asymmetric high-risk/high-reward trading strategy that Helios was built
for. This page explains that system-wide behaviour and the service-layer
responses.

## The strategy

Helios is designed around an asymmetric moonshot strategy:

- positions target extreme multiples (10-100x returns);
- individual position loss is acceptable (99% expected failure rate);
- forced or panic sells guarantee total loss;
- holding through uncertainty preserves recovery potential, its
  *optionality*.

A *forced sell* here is a liquidation based on stale or incorrect data rather
than on ML signals.

## Where should the system fail?

Total price-data failure, with no functioning multi-pool oracle and no
reliable backup price, means one of three situations:

| Situation | What it implies | Best action |
| :-- | :-- | :-- |
| **Solana chain outage** (e.g., Feb 2024, 5-hour outage) | Trades cannot execute anyway; Jupiter needs prices to route. | Wait for recovery |
| **Total network partition** | The system is isolated from the external world; no meaningful action is possible. | Preserve state |
| **Catastrophic local failure** | There are bigger problems than trading; system integrity is compromised. | Fail safe |

In all of them, attempting trades with stale data is worse than inaction. The
same principle applies when Solana is fine but Helios's own connection is
broken: prices cannot be verified, so the system should not trade. The
opportunity cost of missing trades is acceptable against the risk of bad
trades.

## Strategy invariants

The key invariant is **"Predictions are never changed once issued"**:

- the T+15m Frontier prediction stands regardless of subsequent events;
- the T+30m exit multiplier is immutable once set;
- nothing is re-evaluated on post-outage conditions. Positions opened just
  before an outage keep their original predictions; when data returns, exit
  logic resumes with fresh prices but the original multipliers.

The implications:

- **Forced sells = 99% guaranteed loss**; they break the asymmetric bet.
- **Holding preserves optionality**; a position can still hit 100x on
  recovery.
- **Missing new entries is an acceptable opportunity cost** (safety over
  FOMO).

Hence the core principle: **uncertainty should halt new actions, not force
exits.**

## How the fallback cascade works

The price oracle returns an actual price or `None`:

```python
async def get_best_effort_sol_usd() -> Optional[Decimal]:
    # Returns actual price or None – no degraded fallbacks and no vendor dependency
    # Source: in-memory canary (pipeline) or committee rows from the DB (trading)
    quote = await self.get_best_effort_sol_usd_quote()
    if quote is not None:
        return quote.price

    return None  # Signal "I don't know" clearly
```

With `VALIDATION_HARNESS_MODE=true` (default false), it returns
`SOL_USD_FALLBACK_DISPLAY` instead of `None`.

Each service responds without special handling:

- **Pipeline service.** Continues collecting all available data, logs the
  degraded state without halting, and keeps a heartbeat showing "alive but
  degraded". Collection is not decision-making. Live volume for a swap whose
  USD leg is WSOL is valued at `SOL_USD_FALLBACK_DISPLAY`, so the pool's
  volume windows keep rotating; backfill leaves the same swap unpriced. The
  labeller's initial-liquidity check returns no value for WSOL pools.
- **Prediction service.** A frontier candidate needs a non-null
  `liquidity_usd` in its last `pool_timeseries` row at or before its cutoff.
  For WSOL-quoted pools that value stays `NULL` without the SOL price, so a
  pool whose cutoff falls in the gap gets no frontier prediction. Pools that
  reach their cutoff after prices return are predicted as usual.
- **Trading service.** SOL-quoted BUYs do not go ahead: they are skipped at
  execution (`SOL_PRICE_UNAVAILABLE`), or rejected by the risk engine
  (`liquidity_check_error`) once the pool's latest `liquidity_usd` is
  `NULL`. USDC- and USD1-quoted entries continue under the default
  `LIVE_BUY_CAPITAL_SOURCE=ledger`; with `wallet_reconciled` and the default
  `ENABLE_SOL_INPUT=true`, every BUY is rejected
  (`capital_snapshot_unavailable`). No component writes `trading:paused`:
  the global pause is a manual operator key. The worker blocks new entries
  while that key holds `"paused": true`, and treats a read or parse error as
  paused. Existing positions are held: price-based exits on WSOL-quoted
  positions wait for a price, and the max-hold-time exit still fires. When
  prices return, the service honours the original exit predictions: inaction
  over wrong action.

## Rejected: graduated fallbacks

The first design considered a fallback chain, tried in order:

1. External (fresh)
2. Canary (fresh)
3. Database last-known-good
4. Hardcoded constant

It was rejected because each fallback degrades decision quality, stale
prices in volatile crypto are meaningless, the chain creates false
confidence in bad data, and it adds complexity without value.

The one exception is a display fallback constant, `SOL_USD_FALLBACK_DISPLAY`
(default 70.0, a ballpark of the SOL price in December 2026):

```python
async def get_sol_usd_display() -> Decimal:
    # Display value; falls back to the constant
    return await get_best_effort_sol_usd() or SOL_USD_FALLBACK_DISPLAY
```

The code also uses this constant when `lamports_to_usd` has no price (fee
USD and live WSOL-leg `volume_usd`), for Jito tip sizing and for the
estimated SELL FX rate.

## The canary's role

The canary is the internal SOL/USD price of the multi-pool on-chain oracle,
maintained by the RPC pipeline and `PriceOracle`. The trading service
computes the same committee price from `pool_timeseries` rows. The committee
price plays three roles:

1. **Committee-derived price.** It aggregates SOL/USD from a fixed committee
   of four deep SOL/USDC pools (Raydium V4, Raydium CLMM, Meteora DAMM v2,
   Orca Whirlpool) and one Raydium CLMM WSOL/USD1 pool via median and outlier
   rejection.
2. **Confidence signal.** It exposes confidence levels
   (`HIGH`/`MEDIUM`/`LOW`/`NONE`) and per-pool inclusion metrics for
   observability and future risk controls.
3. **Failure signal.** It returns `None` (or `confidence="NONE"`) when the
   committee cannot produce a trustworthy price, for example when all pools
   are stale or deeply inconsistent.

External SOL/USD prices serve only offline backfill tooling (the Bitquery
ingest into `sol_usd_historical`); `get_best_effort_sol_usd()` does not use
them on the live trading path, and no divergence guard compares the canary
with them. The canary's job is to
provide a venue-aligned on-chain SOL/USD price and to signal uncertainty
clearly by returning `None` instead of degrading to stale or vendor-only
data.

## Design principles

- **"Sophisticated Simplicity".** One simple rule, no data = no action, with
  no complex fallback chains; each service behaves naturally.
- **"Fail Safe, Not Fail Operational".** Safety through inaction preserves
  capital during uncertainty and keeps degraded states clear. "Operational"
  with bad data is worse than "safely paused", because the asymmetric
  strategy amplifies the cost of wrong decisions.
- **"PostgreSQL as Message Bus".** A null price naturally prevents message
  creation, so there are no special "degraded message" types and database
  state remains consistent.

`None` is an unambiguous failure mode, which also simplifies debugging: it is
clear when and why the system halted.

## References

- Design documents (not distributed): the proto-spec "Central SOL/USD Feed",
  the implementation "Central SOL/USD Feed Implementation", and the analysis
  "Implementation Analysis".
- ADR-056: USDC-only trading strategy (reinforces hold vs. panic-sell).
