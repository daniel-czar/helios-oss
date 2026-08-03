---
id: 9f0e5b3a2c1d4e78
alias: "chronic foil believe tunnel acoustic invite"
kind: kb
title: "Multi-Pool On-Chain SOL/USD Oracle — TL;DR"
created: 2025-12-12
updated: 2026-05-04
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
    heading: "2. Runtime Model"
---

# Knowledge Base – Multi-Pool On-Chain SOL/USD Oracle – TL;DR

## 0. Overview

**Summary:**  
Helios now derives live SOL/USD from a five-pool on-chain committee, not from CoinGecko plus a single canary. The live committee is four SOL/USDC pools plus the chosen Raydium CLMM `WSOL/USD1` lane `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`, and the runtime does not perform a USD1-specific peg check.

**Scope:**  
Quick mental model of where the live SOL/USD price comes from, how `MultiPoolOracleStage` aggregates it, and what operators should verify.

**Non-goals:**  
This page does not cover backfill reconstruction, historical oracle versions in detail, or settlement behavior for USD1 trading.

---

## 1. Definitions & Terminology

- **Oracle committee** — The fixed `ORACLE_COMMITTEE_POOLS` set used by the live runtime.
- **Direct-USD pair** — A pool where one side is `WSOL` and the other side is a WS1 direct-USD mint (`USDC` or `USD1`).
- **MultiPoolOracleStage** — The RPC pipeline stage that converts fresh committee snapshots into one SOL/USD canary value.
- **Canary** — The in-memory SOL/USD value stored in `PriceOracle` and used by the live best-effort read path.
- **Confidence** — `HIGH`, `MEDIUM`, `LOW`, or `NONE`, based on how many fresh committee pools contributed and whether they agreed closely enough.
- **Pool exclusion reason** — The current runtime reasons a committee pool can be skipped: `stale`, `missing_timestamp`, `missing_price`, and `unsupported_pair`.

---

## 2. Runtime Model

- **Committee composition (mainnet):**
  - Raydium V4 SOL/USDC — `58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2`
  - Raydium CLMM SOL/USDC — `3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv`
  - Meteora DAMM v2 SOL/USDC — `8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie`
  - Orca Whirlpool SOL/USDC — `Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE`
  - Raydium CLMM WSOL/USD1 — `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`

- **Orientation handling:**
  - `WSOL/USDC` and `WSOL/USD1` use `token1_price_vs_token2` directly as SOL/USD.
  - `USDC/WSOL` and `USD1/WSOL` are inverted to derive SOL/USD.
  - Any other pair shape is excluded as `unsupported_pair`.

- **Aggregation semantics:**
  - `>= 3` fresh pools: median with outlier rejection.
  - `2` fresh pools: arithmetic average if pair deviation is acceptable.
  - `1` fresh pool: accepted at `LOW` confidence.
  - `0` fresh pools: returns `None` with `NONE` confidence.

- **Important current-policy note:**
  - The live runtime treats USD1 as a direct-USD lane for this oracle.
  - There is no USD1-specific peg validation or `peg_deviation` exclusion path in the current live code.

---

## 3. Data Flow

- Every pipeline cycle:
  1. `SnapshotStage` emits pool snapshots, including committee pools.
  2. `MultiPoolOracleStage` filters to committee members, enforces freshness, resolves SOL/direct-USD orientation, and aggregates a canary price.
  3. `PriceOracle.update_canary(price, ts, confidence, pools_used)` stores the result.

- Every ops loop:
  - `rpc_pipeline_orchestrator` reads the canary through `PriceOracle.get_canary_with_confidence()`.
  - It persists:
    - `sol_usd_oracle_price`
    - `sol_usd_oracle_timestamp`
    - `sol_usd_oracle_confidence`
    - `sol_usd_oracle_pools_used`

- Live trading usage:
  - `PriceOracle.get_best_effort_sol_usd()` reads the canary path only.
  - CoinGecko is no longer part of the live best-effort decision path.

---

## 4. What Changed Vs Older Oracle Notes

- Older writeups that mention a 3-pool committee are historical.
- Older writeups that mention live USD1 peg validation are historical.
- The current runtime is a five-pool multi-protocol committee with one chosen USD1 lane.
- The chosen USD1 lane is fixed to `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

---

## 5. Operational Proof

**Confirm startup resolved the intended committee rows:**

```bash
grep "Resolved SOL/USD oracle committee from DB" logs/helios.log
```

**Confirm the ops loop is persisting current oracle state:**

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

**Expected proof points:**

- `sol_usd_oracle_price` is recent and non-null.
- `sol_usd_oracle_confidence` matches current committee health.
- `sol_usd_oracle_pools_used` is a JSON list of the last contributing committee pools.
- When the USD1 lane is healthy, `sol_usd_oracle_pools_used` can include `AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS`.

---

## 6. Pitfalls & Gotchas

- Do not assume CoinGecko participates in the live canary path.
- Do not assume a live USD1 peg guard exists just because older docs mention it.
- Do not assume committee membership comes from ad hoc config; the orchestrator resolves `ORACLE_COMMITTEE_POOLS` from DB rows at startup.

---

## 7. References

- `helios/constants.py`
- `helios/orchestrator/pipeline/stages/multi_pool_oracle_stage.py`
- `helios/orchestrator/rpc_pipeline_orchestrator.py`
- `helios/trading/price_oracle.py`
- `docs/knowledge/4d7a9f2c6e3b1580_kb_sol_usd_price_feed.md`
