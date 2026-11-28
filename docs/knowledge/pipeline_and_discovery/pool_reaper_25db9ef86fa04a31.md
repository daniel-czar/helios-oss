---
id: 25db9ef86fa04a31
kind: kb
title: "Pool Reaper (Undertaker) — Heuristics, DAL, Orchestration"
created: 2025-11-26
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Liquidity-threshold-based pool inactivation: heuristic, DAL writes, orchestrator scheduling, dry-run controls."
tags: [reaper, pipeline, lifecycle, liquidity, inactivation]
projects: [project_helios]
code_paths:
  - helios/lifecycle_module.py
  - helios/orchestrator/pipeline/stages/
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADRs 127–129: Reaper heuristic, Service DALs, SQL-side aggregation"
anchors:
  - id: 3a6a0c2c6b1f4d51
    key: mechanics
    heading: "How it works"
  - id: 8b9c2fd0e8d3436a
    key: pitfalls
    heading: "Pitfalls"
---

# Pool reaper

The pool reaper (internally "Undertaker") sets dead liquidity pools to
`INACTIVE`, so the RPC pipeline stops spending RPC and database capacity on
them. It runs on a periodic loop inside the RPC pipeline orchestrator and
records why it reaped each pool in `reaped_reason`, `reaped_meta` and
`reaped_at`.

It reads `pools`, `pool_timeseries` and `open_positions` and writes only to
`pools`: it changes `pools.status` and the provenance columns, and deletes no
data.

Out of scope: trading and prediction actions; re-enabling reaped pools;
detecting protocol-level rug pulls beyond the liquidity signal; backfilling
reap reasons for pools that were already inactive.

## The decision rule

A pool is reaped only when all of these hold at the same time:

| Condition | Setting | Default |
| :-- | :-- | :-- |
| Lifecycle is `ACTIVE`, `EARLY_COOLDOWN` or `LATE_COOLDOWN` | | |
| Older than the grace period | `REAPER_GRACE_MINUTES` | `31` |
| Not the reference pool, the pricing canary marked `is_reference_pool = true` | | |
| No position in `OPEN`, `PENDING_EXIT` or `EXIT_AMBIGUOUS` | | |
| Enough non-null `liquidity_usd` samples in the recent window | `REAPER_MIN_VALID_SAMPLES` of `REAPER_LOOKBACK_WINDOWS` | `20` of `40` |
| Median liquidity across that window below the threshold | `REAPER_LIQUIDITY_THRESHOLD_USD` | `50` |
| The most recent N samples all below the threshold | `REAPER_CONSEC_WINDOWS` | `8` |

With 15-second snapshots, 40 windows cover up to 10 minutes and 8
consecutive windows about 2 minutes of continuously low liquidity. The
sample minimum stops the rule from acting on sparse data. The median smooths
noise across the window, and the consecutive check makes sure the recent
state is consistently low. Two examples:

- The last 8 snapshots are all below `$50`, but the window median is `$65`:
  the pool is **not** reaped.
- The median is `$30`, but only 7 of the last 8 snapshots are below `$50`:
  the pool is **not** reaped.

The rule is a conservative dead-pool filter rather than an immediate
dead-on-arrival kill switch. To make it act sooner, lower
`REAPER_GRACE_MINUTES` first, then the threshold and the required
consecutive window count.

## How it works

- **Scheduling.** `RpcPipelineOrchestrator` creates `PoolReaper`
  (`helios/workers/reaper.py`) and runs it in its own async loop when
  `REAPER_ENABLED` is set, every `REAPER_INTERVAL_SECONDS` (default 300 s).
  The coarse cadence keeps DB and RPC contention low.
- **SQL.** `ReaperDataAccess` (`helios/database/reaper.py`) holds the SQL for
  manual and heuristic reaps.
- **Manual reaps run first.** An operator flags a pool with
  `manual_inactive=TRUE`. The next cycle runs
  `UPDATE pools ... WHERE manual_inactive=TRUE AND status!='INACTIVE' RETURNING pool_address`,
  sets `reaped_reason='manual'`, stamps `reaped_at` and resets
  `manual_inactive` to false.
- **Heuristic reaps** run one query:
  1. `candidates` — lifecycle, not the reference pool, older than
     `REAPER_GRACE_MINUTES`, no open positions;
  2. `timeseries_stats`, a LATERAL scan over the last
     `REAPER_LOOKBACK_WINDOWS` rows inside a `lookback_minutes` buffer —
     computes `valid_samples`, `median_liq` and `recent_failures` among the
     latest `REAPER_CONSEC_WINDOWS`;
  3. `reapable` — applies the sufficiency and threshold checks;
  4. the update — `status='INACTIVE'`, `reaped_at`,
     `reaped_reason='liquidity_threshold'` and
     `reaped_meta={median, threshold, valid_samples, consecutive_required}`.
- **Lookback buffer.**
  `lookback_minutes = int((LOOKBACK_WINDOWS * 15 / 60) * 1.5) + 5`, currently
  20 minutes. It allows 1.5 times the nominal span plus 5 minutes, so the
  query still finds N recent rows under clock skew or lag. The grace period
  (31 minutes) is longer, so it still governs when the rule can first fire.
- **Dry run.** With `REAPER_DRY_RUN=true` the reaper logs "Would reap X
  pools" with a few addresses and leaves the database unchanged.
- **After a reap.** `SamplingStrategy.should_snapshot` returns `False` for
  `INACTIVE` pools, so sampling stops.

Configuration (`AppConfig`): `REAPER_ENABLED`, `REAPER_DRY_RUN`,
`REAPER_INTERVAL_SECONDS`, `REAPER_GRACE_MINUTES`,
`REAPER_LIQUIDITY_THRESHOLD_USD` (Decimal), `REAPER_LOOKBACK_WINDOWS`,
`REAPER_CONSEC_WINDOWS`, `REAPER_MIN_VALID_SAMPLES`.

## Pitfalls

- **Median precision.** `PERCENTILE_CONT` returns double precision (a float
  in Python). That is acceptable for diagnostics; the persisted threshold
  stays consistent with the Decimal configuration.
- **Reference pool.** Mark exactly one; candidates exclude it through
  `is_reference_pool=false`.
- **Migration order.** Deploy `add_pool_reaper_columns_20251126` before you
  enable `REAPER_ENABLED`, or the reaper fails on missing columns.
- **Indexes.** The partial index on `manual_inactive=true` speeds up manual
  reaps. The unique `(pool_address,timestamp)` index on `pool_timeseries`
  must exist for efficient lateral scans.
- **No resurrection.** A reaped pool does not become `ACTIVE` again
  automatically; re-enabling one is an operator action.

## References

- Design: a private design specification (not distributed) defined the AND
  heuristic on maturity, data sufficiency, median liquidity and a
  consecutive-below-threshold streak.
- ADRs: @doc[4e1579c664b94791] (ADR‑127, ADR‑128, ADR‑129)
- Code: `helios/workers/reaper.py`, `helios/database/reaper.py`,
  `helios/orchestrator/rpc_pipeline_orchestrator.py`
- Migration: `scripts/migrations/versions/pool_reaper_20251126.py`
