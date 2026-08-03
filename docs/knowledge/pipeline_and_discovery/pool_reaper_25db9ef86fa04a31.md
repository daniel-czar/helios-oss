---
id: 25db9ef86fa04a31
kind: kb
title: "Pool Reaper (Undertaker) — Heuristics, DAL, Orchestration"
created: 2025-11-26
updated: 2026-08-03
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
    heading: "4. How It Works (Mechanics)"
  - id: 8b9c2fd0e8d3436a
    key: pitfalls
    heading: "6. Pitfalls & Gotchas"
---

# Knowledge Base – Pool Reaper (Undertaker)

## 0. Overview

Summary (1–3 sentences):  
The Pool Reaper automatically transitions “dead” liquidity pools to INACTIVE to conserve RPC/DB resources, while preserving provenance about why a pool was reaped. It uses a robust, low-liquidity heuristic and runs on a periodic cadence inside the RPC pipeline orchestrator.

Scope (optional):  
Applies to RPC pipeline domain (pools, pool_timeseries, open_positions). Explicitly excludes trading actions and prediction subsystems; it is read-only across time-series, and write-scoped to `pools` only.

Non‑goals:  
- Re-enabling previously reaped pools (future enhancement could consider resurrection heuristics).  
- Detecting protocol level “rug pulls” beyond the liquidity signal.  
- Backfilling historical “reap reasons” for already inactive pools.

---

## 1. Definitions & Terminology
- Reaping — Transitioning a pool’s `status` to `INACTIVE` with provenance (`reaped_reason`, `reaped_meta`, `reaped_at`).
- Lookback Windows — Number of most recent snapshots considered for statistics (`REAPER_LOOKBACK_WINDOWS`).
- Consecutive Windows — The most recent N snapshots that must all be below threshold (`REAPER_CONSEC_WINDOWS`).
- Valid Samples — Non-null `liquidity_usd` rows counted over the lookback window (enforces data sufficiency).
- Reference Pool — The canonical pricing canary (excluded from reaping). Marked via `is_reference_pool = true`.

---

## 2. Background & Context
- Motivation: Reduce steady-state load by not sampling/processing pools that have effectively “died” (liquidity collapsed), while keeping the system’s decision trail auditable.
- Precedent: a private design specification defined an AND heuristic based on
  maturity, data sufficiency, median liquidity, and a
  consecutive-below-threshold streak.
- Operational: The reaper runs on a coarse cadence (default 5m) to minimize DB/RPC contention and relies on partial indexes and lateral scans to stay efficient.

---

## 3. Core Concepts & Model
- Heuristic (all must hold):
  1) Lifecycle in {ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN}  
  2) Pool age > grace period  
  3) Safety: not reference pool AND no open positions  
  4) Data sufficiency: ≥ min valid samples in window  
  5) Liquidity collapse: median < threshold AND the most recent N windows all < threshold
- Provenance-first design: `reaped_reason` and `reaped_meta` document how/why a decision was made, aiding operator auditability.
- Non-destructive: The reaper does not delete time-series and does not alter non-target tables; it simply updates `pools` status + provenance.

---

## 4. How It Works (Mechanics)
- Execution Model
  - Component: `PoolReaper` worker (`helios/workers/reaper.py`).
  - DAL: `ReaperDataAccess` (`helios/database/reaper.py`) encapsulates SQL for manual and heuristic reaps.
  - Orchestration: Instantiated and scheduled by `RpcPipelineOrchestrator` with its own async loop (gated by `REAPER_ENABLED`).
- Cadence
  - Interval: `REAPER_INTERVAL_SECONDS` (default 300s).  
  - Dry run: `REAPER_DRY_RUN` logs candidates without DB updates.
- Heuristic Query (summary)
  - `candidates`: lifecycle, not reference, matured by `REAPER_GRACE_MINUTES`, no open positions.  
  - `timeseries_stats` (LATERAL): last `REAPER_LOOKBACK_WINDOWS` rows within `lookback_minutes` buffer; compute `valid_samples`, `median_liq`, and `recent_failures` among the most recent `REAPER_CONSEC_WINDOWS`.  
  - `reapable`: enforce sufficiency and threshold; all of the last N must be below threshold and the median across the window is below threshold.  
  - Update: set `status='INACTIVE'`, stamp `reaped_at`, set `reaped_reason='liquidity_threshold'`, record `reaped_meta={median, threshold, valid_samples, consecutive_required}`.
- Manual Kill
  - Precedence: runs before heuristic.  
  - Behavior: `UPDATE pools ... WHERE manual_inactive=TRUE AND status!='INACTIVE' RETURNING pool_address` + reset `manual_inactive` to false; sets `reaped_reason='manual'`.
- Sampling Strategy Guard
  - `SamplingStrategy.should_snapshot` returns False for `INACTIVE` to short-circuit future sampling.
- Configuration (AppConfig)
  - `REAPER_ENABLED`, `REAPER_DRY_RUN`, `REAPER_INTERVAL_SECONDS`, `REAPER_GRACE_MINUTES`,  
    `REAPER_LIQUIDITY_THRESHOLD_USD` (Decimal), `REAPER_LOOKBACK_WINDOWS`, `REAPER_CONSEC_WINDOWS`, `REAPER_MIN_VALID_SAMPLES`.
- Derived Lookback Buffer
  - `lookback_minutes = int((LOOKBACK_WINDOWS * 15 / 60) * 1.5) + 5`  
    Rationale: With a 15s snapshot cadence, buffer 1.5x plus 5 minutes to ensure we capture N recent rows under clock skew/lag.

## 4.1 Practical Decision Rule (Plain English)
- The rule is stricter than “8 bad windows out of 40 means kill.”
- A pool is reaped only if all of the following are true at the same time:
  1) it is old enough (`REAPER_GRACE_MINUTES`),
  2) it is not a reference pool,
  3) it has no open or pending-exit positions,
  4) at least `REAPER_MIN_VALID_SAMPLES` non-null liquidity observations exist in the recent window,
  5) the median liquidity across the recent window is below `REAPER_LIQUIDITY_THRESHOLD_USD`, and
  6) the most recent `REAPER_CONSEC_WINDOWS` observations are all below `REAPER_LIQUIDITY_THRESHOLD_USD`.
- With the current defaults:
  - `REAPER_LIQUIDITY_THRESHOLD_USD = 50`
  - `REAPER_LOOKBACK_WINDOWS = 40`
  - `REAPER_CONSEC_WINDOWS = 8`
  - `REAPER_MIN_VALID_SAMPLES = 20`
  - `REAPER_GRACE_MINUTES = 31`
- Practical interpretation with 15-second snapshots:
  - `40` windows is up to 10 minutes of recent snapshots.
  - `8` consecutive windows is about 2 minutes of continuously bad recent liquidity.
  - `20` valid samples means the rule refuses to act on very sparse data.
  - the derived `lookback_minutes` buffer is currently 20 minutes, but the pool still must be older than 31 minutes before the rule can fire.
- Two examples:
  - If the most recent 8 snapshots are all below `$50`, but the median across the recent 40 snapshots is `$65`, the pool is **not** reaped.
  - If the median is `$30`, but only 7 of the latest 8 snapshots are below `$50`, the pool is **not** reaped.
- Operational consequence:
  - The current liquidity reaper is a conservative dead-pool filter, not an immediate “dead on arrival” kill switch.
  - To make it more DOA-like, the main tuning lever is `REAPER_GRACE_MINUTES`, followed by the threshold and the required consecutive window count.

---

## 5. Examples & Use Cases
- Example A (Dry Run):  
  Set `REAPER_DRY_RUN=true` and `REAPER_LIQUIDITY_THRESHOLD_USD=50`. In a low-liquidity environment, the reaper logs “Would reap X pools” and lists a few addresses. DB remains unchanged.
- Example B (Live Heuristic):  
  With defaults and production timeseries, a pool that has aged >31m, has no open positions, and whose last 8 snapshots all show `liquidity_usd < 50` with a median < 50 will be switched to `INACTIVE`, with `reaped_meta` documenting the metrics.
- Example C (Manual Kill):  
  An operator flags `manual_inactive=true` on a problematic pool; the next cycle reaps it with reason `manual`, clears the flag, and timestamps `reaped_at`.

---

## 6. Pitfalls & Gotchas
- Data sparsity: If fewer than `REAPER_MIN_VALID_SAMPLES` exist in the lookback, the pool is not reaped (prevents decisions on poor data).
- Median precision: `PERCENTILE_CONT` returns double precision (float in Python). This is acceptable for diagnostics; persisted thresholds are consistent with Decimal configuration.
- Open positions: The safety `NOT EXISTS` filter prevents reaping if any positions are `OPEN`, `PENDING_EXIT`, or `EXIT_AMBIGUOUS`.
- Reference pool: Ensure only a single reference pool is marked; it is excluded by `is_reference_pool=false` in candidates.
- Migration order: Deploy `add_pool_reaper_columns_20251126` before enabling `REAPER_ENABLED` to avoid column-missing errors.
- Indexing: The partial index on `manual_inactive=true` accelerates manual ops. Ensure the unique `(pool_address,timestamp)` index on `pool_timeseries` exists for efficient lateral scans.

---

## 7. FAQ
- Q: Can a reaped pool become ACTIVE again automatically?  
  A: Not currently. Resurrection logic is out of scope; re-enabling would be an operator action or future enhancement.
- Q: Why both median and consecutive checks?  
  A: Median reduces noise across the window; consecutive failures ensure the recent state is consistently below threshold.
- Q: Does the reaper delete data?  
  A: No. It only updates `pools.status` and provenance columns.

---

## 8. References
- Spec: not distributed
- ADRs: @doc[4e1579c664b94791] (ADR‑127, ADR‑128, ADR‑129)
- Code: `helios/workers/reaper.py`, `helios/database/reaper.py`, `helios/orchestrator/rpc_pipeline_orchestrator.py`
- Migration: `scripts/migrations/versions/pool_reaper_20251126.py`
