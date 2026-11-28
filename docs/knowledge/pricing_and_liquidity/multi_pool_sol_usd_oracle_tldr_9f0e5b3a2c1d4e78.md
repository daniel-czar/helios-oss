---
id: 9f0e5b3a2c1d4e78
alias: "chronic foil believe tunnel acoustic invite"
kind: kb
title: "Multi-Pool On-Chain SOL/USD Oracle — TL;DR"
created: 2025-12-12
updated: 2026-11-28
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
summary: "Current-runtime TL;DR for the five-pool SOL/direct-USD oracle, including the chosen WSOL/USD1 lane and the removal of live USD1 peg validation."
tags: [pricing, oracle, sol, usd, multi-pool, tldr]
projects: [project_helios]
code_paths:
  - helios/pricing/
links:
  - rel: see_also
    id: 4d7a9f2c6e3b1580
    note: "KB: Central SOL/USD Price Feed with Canary Guard"
  - rel: see_also
    id: 1573a11808a84090
    note: "KB: SOL/USD Price Feed – Fallback Philosophy & System Behavior"

anchors:
  - id: 9f0e5b3a2c1d4e78-model
    key: model
    heading: "Runtime model"
---

# Multi-pool SOL/USD oracle in brief

Helios derives live SOL/USD from a committee of five on-chain pools, not from
CoinGecko plus a single canary. This page is the short mental model: where the
live price comes from, how `MultiPoolOracleStage` aggregates it, and what
operators verify.

Out of scope: backfill reconstruction, historical oracle versions in detail,
and settlement behaviour for USD1 trading.

## Runtime model

The committee is the fixed `ORACLE_COMMITTEE_POOLS` set: four SOL/USDC pools
plus the chosen Raydium CLMM `WSOL/USD1` lane. On mainnet:

| Pool | Address |
| :-- | :-- |
| Raydium V4 SOL/USDC | `58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2` |
| Raydium CLMM SOL/USDC | `3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv` |
| Meteora DAMM v2 SOL/USDC | `8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie` |
| Orca Whirlpool SOL/USDC | `Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE` |
| Raydium CLMM WSOL/USD1 | `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS` |

The orchestrator resolves `ORACLE_COMMITTEE_POOLS` from DB rows at startup;
membership does not come from ad hoc config.

Every committee pool is a direct-USD pair: one side is `WSOL`, the other a WS1
direct-USD mint (`USDC` or `USD1`). The runtime treats USD1 as a direct-USD
lane for this oracle. It performs no USD1-specific peg validation, and the
live code has no `peg_deviation` exclusion path.

**Orientation.** `WSOL/USDC` and `WSOL/USD1` use `token1_price_vs_token2`
directly as SOL/USD. `USDC/WSOL` and `USD1/WSOL` are inverted to derive
SOL/USD. Any other pair shape is excluded as `unsupported_pair`. There are
other exclusion reasons, such as `stale`, `missing_timestamp` and
`missing_price`.

**Aggregation.** Confidence is `HIGH`, `MEDIUM`, `LOW` or `NONE`, depending on
how many fresh committee pools contributed and whether they agreed closely
enough:

| Fresh pools | Result |
| :-- | :-- |
| `>= 3` | median with outlier rejection |
| `2` | arithmetic average, if the pair deviation is acceptable |
| `1` | accepted at `LOW` confidence |
| `0` | `None`, with `NONE` confidence |

## Data flow

Every pipeline cycle:

1. `SnapshotStage` emits pool snapshots, including the committee pools.
2. `MultiPoolOracleStage` filters to committee members, enforces freshness,
   resolves SOL/direct-USD orientation, and aggregates a canary price.
3. `PriceOracle.update_canary(price, ts, confidence, pools_used)` stores the
   result as the canary: the in-memory SOL/USD value in the pipeline's
   `PriceOracle` that the pipeline's own best-effort reads use.

Every ops loop, `rpc_pipeline_orchestrator` reads the canary through
`PriceOracle.get_canary_with_confidence()` and persists
`sol_usd_oracle_price`, `sol_usd_oracle_timestamp`,
`sol_usd_oracle_confidence` and `sol_usd_oracle_pools_used`.

Live trading reads `PriceOracle.get_best_effort_sol_usd()` in its own
process: it reads the committee pools' latest `pool_timeseries` rows and
recomputes the price with the same `compute_sol_usd_oracle` rules
(`helios/pricing/sol_usd_committee.py`). CoinGecko is not part of the live
best-effort decision path.

## Verify

Confirm startup resolved the intended committee rows:

```bash
grep "Resolved SOL/USD oracle committee from DB" logs/helios.log
```

Confirm the ops loop is persisting current oracle state:

```sql
SELECT key, value, updated_at
FROM pipeline_state
WHERE key IN (
  'sol_usd_oracle_price',
  'sol_usd_oracle_timestamp',
  'sol_usd_oracle_confidence',
  'sol_usd_oracle_pools_used'
);
```

Expected:

- `sol_usd_oracle_price` is recent and non-null.
- `sol_usd_oracle_confidence` matches current committee health.
- `sol_usd_oracle_pools_used` is a JSON list of the last contributing
  committee pools. When the USD1 lane is healthy, it can include
  `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

## Older oracle notes

Writeups that mention a 3-pool committee or live USD1 peg validation describe
earlier versions. Do not assume a live USD1 peg guard exists, or that
CoinGecko participates in the live canary path, because an older document
says so. The current runtime is a five-pool multi-protocol committee with one
chosen USD1 lane, fixed to `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

## References

- `helios/constants.py`
- `helios/pricing/sol_usd_committee.py`
- `helios/orchestrator/pipeline/stages/multi_pool_oracle_stage.py`
- `helios/orchestrator/rpc_pipeline_orchestrator.py`
- `helios/trading/price_oracle.py`
- [SOL/USD Price Feed](sol_usd_price_feed_4d7a9f2c6e3b1580.md)
