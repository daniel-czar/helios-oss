---
id: 770238d37c60468d
kind: kb
title: "Swap-Level Persistence Gates — RPC Pipeline Architecture and Enablement Protocol"
created: 2026-04-27
updated: 2026-08-03
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
summary: "Three independent gates that control swap-level persistence (env flag, per-pool gate, hardcoded trader-windows lock); enablement protocol when ready."
tags: [trading, swap, persistence, gate, pumpswap]
projects: [project_helios]
code_paths:
  - helios/config.py
  - helios/database/pipeline.py
  - helios/orchestrator/pipeline/stages/
---

# Swap-Level Persistence Gates — RPC Pipeline Architecture and Enablement Protocol

## TL;DR

The live RPC pipeline does **not** persist per-swap or per-trader-window data
for the fresh PumpSwap cohort by default. This is by design — three independent
gates control the relevant write paths, and all three are currently closed:

1. **`PERSIST_INDIVIDUAL_SWAPS`** — env-driven, default `False`. Controls whether `swap_transactions` writes are attempted at all.
2. **Per-pool `swaps:persist_enabled:<pool_id>`** — `pipeline_state` row, default absent (= disabled). Even with the env on, swap rows only land for pools that are explicitly opted in.
3. **`PERSIST_TRADER_WINDOWS`** — currently **hardcoded** to `False` in `helios/config.py:353-355`, not env-driven. The `unique_traders_windows` table is unwritable until the hardcode is undone.

A fourth piece (`pool_traders` table) is **dead code** — `store_pool_traders()` in `helios/database/pipeline.py:1267` exists but has no live callers; only tests reference it. The table will remain empty regardless of any flag.

---

## What the Live Pipeline Currently Writes

For a representative fresh RPC PumpSwap pool:

| Table | Rows for fresh PumpSwap | Why |
|---|---|---|
| `pool_timeseries` | populated (active snapshots) | core 15s loop, no gate |
| `volume_windows_15s` | populated (when `PERSIST_VOLUME_WINDOWS=true`, default) | aggregate-level, written by VolumeCollector |
| `swap_transactions` | **0** | gated (env + per-pool) |
| `unique_traders_windows` | **0** | gated (hardcoded False) |
| `pool_traders` | **0** | dead DAL function, no callers |

Rows already present in `swap_transactions` may come from a private historical
ML-lab backfill cohort rather than the live RPC path. Exact production counts
and cohort dates are not published in this reference release.

---

## The Three Persistence Paths

### Path 1 — `swap_transactions` (per-swap rows)

**Writer:** `helios/collectors/volume_collector.py:576-654` → `pipeline.store_swap_transactions(...)` → `helios/database/pipeline.py:1553` (`INSERT INTO swap_transactions`).

**Schema (post-2026-01-07):** composite key on `(signature, pool_id, slot, timestamp, instruction_index, inner_instruction_index)`. Includes `trader_wallet`, `volume_usd`, `price_per_token`, vault reserve snapshots, fee data, direction, instruction type. This is what the research notebook needs.

**Gates:**
1. `PERSIST_INDIVIDUAL_SWAPS=true` (env, `helios/config.py:280-282`).
2. Per-pool `pipeline_state` row keyed `swaps:persist_enabled:<pool_id>` with truthy value, checked at `helios/collectors/volume_collector.py:663-699` with 60s cache.

### Path 2 — `unique_traders_windows` (15s trader-window rows)

**Writer:** `helios/orchestrator/pipeline/stages/persistence_stage.py:147` → `helios/collectors/unique_trader_collector.py:379` (`INSERT INTO unique_traders_windows`).

**Gate:** `PERSIST_TRADER_WINDOWS=true` only. **No per-pool gate.** Currently impossible to enable without code change — see [The Asymmetry](#the-asymmetry).

### Path 3 — `pool_traders` (cumulative per-pool-per-trader history)

**Writer:** `helios/database/pipeline.py:1267` (`store_pool_traders` DAL function).

**Gate:** none — function is just never called. Grep confirms zero live callers; only test files reference it.

---

## Why the Per-Pool Gate Exists

The per-pool gate (`swaps:persist_enabled:<pool_id>`) was introduced alongside
the composite-key schema migration. The docstring at
`helios/collectors/volume_collector.py:668-669` states the rationale verbatim:

> This is a safety gate so enabling `PERSIST_INDIVIDUAL_SWAPS=true` doesn't accidentally enable high-volume writes for every monitored pool.

**The design reasoning**: the pipeline tracks thousands of pools simultaneously. A global `PERSIST_INDIVIDUAL_SWAPS=true` without a per-pool layer would write swap rows for every pool, including high-volume established Raydium V4 pairs. That would balloon `swap_transactions` rapidly and most of those rows would be irrelevant to whatever workflow needed swap-level data. The per-pool allowlist makes "env on" mean "the code path is live" while requiring an explicit opt-in per pool.

For the fresh PumpSwap cohort use case, this is **exactly the right shape** — flip the env on globally, then seed gate rows for the cohort you care about.

---

## The Asymmetry

**`swap_transactions` has a per-pool gate. `unique_traders_windows` does not.**

This means:
- Enabling `PERSIST_INDIVIDUAL_SWAPS` is targetable: gate row per pool, write only for those pools.
- Enabling `PERSIST_TRADER_WINDOWS` (once the hardcode is removed) would be **global**: every pool with `ENABLE_UNIQUE_TRADERS=true` (default `True`) writes a 15s window row every cycle.

**Volume implication**: a pool with active trading produces 4 rows/minute = ~5,760 rows/day. Across N monitored pools that's `5760 × N` rows/day. At realistic monitoring scale this dwarfs `swap_transactions` growth (which is bounded by actual swap events, and only for opted-in pools).

**Decision needed before enablement**: do we want trader windows to mirror the swap path (add a per-pool gate) or do we accept global writes for the trader case?

---

## Enablement Protocol (When Ready)

Two paths depending on what data is needed.

### Path A — Just per-swap rows (recommended starting point for the notebook)

1. Confirm `PERSIST_INDIVIDUAL_SWAPS=false` is the current env state (no surprise enablement elsewhere).
2. Add `PERSIST_INDIVIDUAL_SWAPS=true` to the private deployment inventory
   under the pipeline service environment variables, after the discovery
   flags.
3. Decide cohort policy:
   - **Manual-seed**: write a one-off script that inserts `pipeline_state` rows for known fresh PumpSwap pools (`UPSERT INTO pipeline_state (key, value) VALUES ('swaps:persist_enabled:<pool_id>', 'true')` per pool).
   - **Auto-seed**: add a worker hook that inserts the gate row when a pool meets the cohort definition (e.g., `program_id = pAMMBay... AND lifecycle_stage = 'EARLY' AND created_at > '2026-04-24'`).
4. Commit + push. Render auto-deploys (`autoDeployTrigger: commit`). Cycle restarts. Forward-only — existing fresh pools already created won't backfill.
5. Verify: query `swap_transactions` for one of the seeded pools after ~30s.

### Path B — Per-swap + trader windows

Path A plus:
1. Decide on the asymmetry: add a per-pool gate to `unique_traders_windows` writes, or accept global enablement.
2. Modify `helios/config.py:353-355` to read `PERSIST_TRADER_WINDOWS` from env (one-line change).
3. (If adding per-pool gate) modify `helios/orchestrator/pipeline/stages/persistence_stage.py:147` to check a `traders:persist_enabled:<pool_id>` key analogous to the swap path.
4. Add `PERSIST_TRADER_WINDOWS=true` to the private deployment inventory.
5. Tests: confirm `tests/collectors/test_unique_trader_comprehensive.py`, `tests/orchestrator/pipeline/stages/test_persistence_stage.py`, `tests/integration/test_cycle_pipeline_stage_composition.py` still pass — the hardcoded `False` may be load-bearing in some assertions.

### Path C — Per-swap + trader windows + cumulative pool_traders

Path B plus:
1. Wire `store_pool_traders` into a live writer. Most natural call site is alongside `unique_traders_windows` writes in PersistenceStage. Schema: append-mode upsert keyed on `(pool_address, trader_address)` with `first_seen` immutable, `last_seen` updated.
2. Decide whether this needs its own gate.

---

## Open Design Questions

These are the questions worth thinking through before flipping anything:

1. **Cohort definition for the swap gate.** Is "fresh post-2026-04-24 PumpSwap" a one-off research need, or a recurring pattern? If recurring, formalize as a worker that auto-seeds based on a query rather than a one-off script.
2. **Trader window asymmetry.** Add a per-pool gate, or accept the global volume? At current monitoring scale, global writes to `unique_traders_windows` may be acceptable if the table has appropriate retention. Without retention, this becomes a long-term cost.
3. **`pool_traders` purpose.** Is the cumulative per-pool-per-trader history actually wanted, or has the use case been subsumed by `swap_transactions` queries? If unwanted, delete the dead DAL function rather than wiring it up.
4. **Backfill strategy for already-existing fresh pools.** The forward-only nature means pools created before flag-flip won't have swap history. If history matters, separate backfill effort needed.
5. **Retention policy.** Once swap rows start flowing for live pools, what is
   the retention window? Historical backfill rows already make the table
   material in size, so live growth compounds.

---

## Source Citations

- Per-swap writer: `helios/collectors/volume_collector.py:576-654`
- Per-pool gate logic: `helios/collectors/volume_collector.py:663-699`
- Composite-key migration: `helios/database/migrations/`
- Swap env flag: `helios/config.py:280-282`
- Trader windows env flag (hardcoded): `helios/config.py:353-355`
- Trader windows writer: `helios/orchestrator/pipeline/stages/persistence_stage.py:147`, `helios/collectors/unique_trader_collector.py:379`
- Dead DAL function: `helios/database/pipeline.py:1267` (`store_pool_traders`)
- Deployment config: private pipeline-service environment block
