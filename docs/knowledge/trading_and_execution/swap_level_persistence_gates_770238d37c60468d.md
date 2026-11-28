---
id: 770238d37c60468d
kind: kb
title: "Swap-Level Persistence Gates — RPC Pipeline Architecture and Enablement Protocol"
created: 2026-04-27
updated: 2026-11-28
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

# Swap-level persistence gates

By default the live RPC pipeline persists no per-swap and no per-trader-window
data for the fresh PumpSwap cohort. This is by design: three independent gates
control the write paths, and all three are closed by default. A fourth table,
`pool_traders`, stays empty whatever the flags say, because its writer,
`store_pool_traders()`, has no live callers.

## What the live pipeline writes

For a representative fresh RPC PumpSwap pool:

| Table | Rows for fresh PumpSwap | Why |
|---|---|---|
| `pool_timeseries` | populated (active snapshots) | core 15s loop, no gate |
| `volume_windows_15s` | populated (when `PERSIST_VOLUME_WINDOWS=true`, default) | aggregate-level, written by VolumeCollector |
| `swap_transactions` | **0** | gated (env + per-pool) |
| `unique_traders_windows` | **0** | gated (hardcoded False) |
| `pool_traders` | **0** | dead DAL function, no callers |

Rows already in `swap_transactions` may come from a private historical ML-lab
backfill cohort rather than the live RPC path. This reference release does not
publish exact production counts or cohort dates.

## The gates

| Gate | Where | Default | Effect |
| :-- | :-- | :-- | :-- |
| `PERSIST_INDIVIDUAL_SWAPS` | env, `helios/config.py` (`AppConfig.__init__`) | `False` | whether `swap_transactions` writes are attempted at all |
| `swaps:persist_enabled:<pool_id>` | `pipeline_state` row, checked in `helios/collectors/volume_collector.py` (`VolumeCollector._is_swap_persist_enabled_for_pool`) with a 60s cache | absent (= disabled) | even with the env flag on, swap rows land only for pools opted in with a truthy value |
| `PERSIST_TRADER_WINDOWS` | **hardcoded** in `helios/config.py` (`AppConfig.__init__`), not env-driven | `False` | `unique_traders_windows` cannot be written until the hardcode is undone |

### `swap_transactions` (per-swap rows)

Writer: `helios/collectors/volume_collector.py` (`VolumeCollector.flush_persistence`) →
`pipeline.store_swap_transactions(...)` → `helios/database/pipeline.py`
(`PipelineDataAccess.store_swap_transactions`, `INSERT INTO swap_transactions`).

The post-2026-01-07 schema has a composite unique key on
`(signature, pool_id, instruction_index, inner_instruction_index)`
and holds `trader_wallet`, `volume_usd`, `price_per_token`, vault reserve
snapshots, fee data, direction and instruction type: the fields the research
notebook needs. The env flag and the per-pool row both gate it.

### `unique_traders_windows` (15s trader-window rows)

Writer: `helios/orchestrator/pipeline/stages/persistence_stage.py` (`PersistenceStage.process`) →
`helios/collectors/unique_trader_collector.py` (`UniqueTraderCollector.flush_persistence`) →
`helios/database/pipeline.py` (`PipelineDataAccess.store_trader_windows`,
`INSERT INTO unique_traders_windows`).

Only `PERSIST_TRADER_WINDOWS=true` gates it; there is **no per-pool gate**.
Enabling it needs a code change; see [The asymmetry](#the-asymmetry).

### `pool_traders` (cumulative per-pool, per-trader history)

Writer: the `store_pool_traders` DAL function in
`helios/database/pipeline.py` (`PipelineDataAccess.store_pool_traders`). It has no gate; grep finds zero live
callers, and only test files reference it.

## Why the per-pool gate exists

The per-pool gate arrived with the composite-key schema migration. The
docstring of `VolumeCollector._is_swap_persist_enabled_for_pool` in
`helios/collectors/volume_collector.py` gives the rationale:

> This is a safety gate so enabling `PERSIST_INDIVIDUAL_SWAPS=true` doesn't accidentally enable high-volume writes for every monitored pool.

In operation the pipeline tracked thousands of pools at once. A global flag
without a per-pool layer would write swap rows for every pool, including
high-volume established Raydium V4 pairs. `swap_transactions` would grow fast, and most of
those rows would be irrelevant to the workflow that needed swap-level data.
With the per-pool allowlist, "env on" means only that the code path is live;
each pool still needs an explicit opt-in.

For the fresh PumpSwap cohort this is the right shape: turn the env flag on
globally, then seed gate rows for the cohort you care about.

## The asymmetry

`swap_transactions` has a per-pool gate; `unique_traders_windows` does not.

- Enabling `PERSIST_INDIVIDUAL_SWAPS` can be targeted: one gate row per pool,
  writes only for those pools.
- Enabling `PERSIST_TRADER_WINDOWS`, once the hardcode is removed, would be
  **global**: every pool with `ENABLE_UNIQUE_TRADERS=true` (default `True`)
  writes a 15s window row every cycle.

An actively traded pool produces 4 rows per minute, about 5,760 rows per day,
so N monitored pools produce `5760 × N` rows per day. At realistic monitoring
scale this dwarfs the growth of `swap_transactions`, which is bounded by
actual swap events and limited to opted-in pools.

## Enabling swap-level persistence

There are three paths, depending on the data you need.

### Path A — per-swap rows only

The recommended starting point for the notebook.

1. Confirm that the current env state is `PERSIST_INDIVIDUAL_SWAPS=false`, so
   nothing else has enabled it unexpectedly.
2. Add `PERSIST_INDIVIDUAL_SWAPS=true` to the private deployment inventory
   under the pipeline service environment variables, after the discovery
   flags.
3. Choose a cohort policy:
   - **Manual seed:** a one-off script inserts `pipeline_state` rows for known
     fresh PumpSwap pools
     (`UPSERT INTO pipeline_state (key, value) VALUES ('swaps:persist_enabled:<pool_id>', 'true')`
     per pool).
   - **Auto seed:** a worker hook inserts the gate row when a pool meets the
     cohort definition (for example
     `program_id = pAMMBay... AND lifecycle_stage = 'EARLY' AND created_at > '2026-04-24'`).
4. Commit and push. Render auto-deploys (`autoDeployTrigger: commit`) and the
   cycle restarts. Persistence is forward-only: fresh pools created before the
   switch are not backfilled.
5. Verify: query `swap_transactions` for one of the seeded pools after about
   30 seconds.

### Path B — per-swap rows and trader windows

Path A, plus:

1. Settle the asymmetry: add a per-pool gate to `unique_traders_windows`
   writes, or accept global enablement.
2. Change the `PERSIST_TRADER_WINDOWS` assignment in `helios/config.py`
   (`AppConfig.__init__`) to read it from the environment (a one-line change).
3. If you add a per-pool gate, change
   `helios/orchestrator/pipeline/stages/persistence_stage.py` (`PersistenceStage.process`) to check a
   `traders:persist_enabled:<pool_id>` key, analogous to the swap path.
4. Add `PERSIST_TRADER_WINDOWS=true` to the private deployment inventory.
5. Confirm that `tests/collectors/test_unique_trader_comprehensive.py`,
   `tests/orchestrator/pipeline/stages/test_persistence_stage.py` and
   `tests/integration/test_cycle_pipeline_stage_composition.py` still pass;
   some assertions may depend on the hardcoded `False`.

### Path C — per-swap rows, trader windows and cumulative `pool_traders`

Path B, plus:

1. Wire `store_pool_traders` into a live writer. The most natural call site is
   next to the `unique_traders_windows` writes in PersistenceStage. Schema:
   append-mode upsert keyed on `(pool_address, trader_address)`, with
   `first_seen` immutable and `last_seen` updated.
2. Decide whether it needs its own gate.

## Open design questions

Settle these before changing any flag:

1. **Cohort definition for the swap gate.** Is "fresh post-2026-04-24
   PumpSwap" a one-off research need or a recurring pattern? If recurring,
   formalise it as a worker that auto-seeds from a query rather than a one-off
   script.
2. **Trader-window asymmetry.** Should trader windows mirror the swap path
   with a per-pool gate, or should global writes be accepted? At the
   monitoring scale observed in production, global writes to
   `unique_traders_windows` may be acceptable if the table has suitable
   retention; without retention they become a long-term cost.
3. **Purpose of `pool_traders`.** Is cumulative per-pool, per-trader history
   wanted, or do `swap_transactions` queries already cover the use case? If it
   is unwanted, delete the dead DAL function rather than wiring it up.
4. **Backfill for existing fresh pools.** Persistence is forward-only, so pools
   created before the switch have no swap history. If that history matters,
   it needs a separate backfill effort.
5. **Retention policy.** Once swap rows flow for live pools, what is the
   retention window? Historical backfill rows already make the table material
   in size, so live growth compounds.

## References

- Composite-key migration: `scripts/migrations/versions/swap_tx_event_level_20260107.py`
- Deployment config: private pipeline-service environment block
