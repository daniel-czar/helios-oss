---
id: 669d4b2a3cd34443
kind: kb
title: "Per-Status Sampling & Split-List Pattern in RPC Pipeline"
created: 2025-01-20
updated: 2026-11-28
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "Per-status sampling and split-list patterns used to control pipeline cost and freshness: ACTIVE always, EARLY every N, LATE every M."
tags: [pipeline, sampling, optimization, cost, freshness]
projects: [project_helios]
code_paths:
  - helios/orchestrator/pipeline/stages/
anchors:
  - id: 669d4b2a3cd34443-CO
    key: concepts
    heading: "Core model"
  - id: 669d4b2a3cd34443-EX
    key: examples
    heading: "Examples"
  - id: 669d4b2a3cd34443-PG
    key: pitfalls
    heading: "Pitfalls"
---

# Per-status sampling and the split-list pattern

The RPC pipeline takes HTTP RPC state snapshots of mature pools
(EARLY_COOLDOWN, LATE_COOLDOWN) less often, which cuts HTTP RPC costs by
75-95%, while WebSocket event monitoring of every pool continues. This page
covers the split-list pattern, sparse database writes, cycle index
persistence, configuration, monitoring and troubleshooting. RPC/WebSocket
infrastructure, pool lifecycle transitions and ML model predictions are out
of scope.

## Why

The legacy Solscan pipeline was pull-based and sampled naturally (60s
EARLY, 300s LATE). The first RPC version snapshotted every pool every 15s,
at excessive cost. The fix came from the cost model:

- **WebSocket:** fixed monthly cost, a continuous event stream that must
  all be processed.
- **HTTP RPC:** metered per request ($X per million calls), the primary
  cost driver. A state snapshot is an HTTP RPC fetch of pool reserves and
  prices via getMultipleAccounts.
- **Database:** storage per row, plus I/O.

WebSocket handlers accumulate metrics in memory continuously, so periodic
HTTP RPC snapshots are enough to checkpoint prices and reserves. Event
monitoring is therefore decoupled from state collection.

For a typical 600-pool setup (100 ACTIVE, 200 EARLY, 300 LATE), HTTP RPC
calls and database storage each fall by 75%, a monthly saving of $2000+ on
Helius.

## Core model

### The split-list pattern

Pools are split into two lists: one for WebSocket subscriptions (all pools,
`pools_monitored`) and one for HTTP RPC snapshots (the sampled subset,
`pools_sampled`).

```python
# Traditional approach (expensive):
for pool in all_pools:
    subscribe_websocket(pool)     # Fixed cost
    fetch_state_rpc(pool)          # Metered cost - EVERY pool
    write_to_db(pool)              # Storage cost - EVERY pool

# Split-List approach (optimized):
pools_monitored = get_all_pools()
pools_sampled = apply_sampling_filter(pools_monitored)

for pool in pools_monitored:         # ALL pools
    subscribe_websocket(pool)       # Preserves metrics

for pool in pools_sampled:     # SUBSET only
    fetch_state_rpc(pool)          # Reduced by 75-95%
    write_to_db(pool)              # Sparse writes
```

### Sampling logic

The cycle index is a monotonic counter that increments every 15 seconds;
sampling is modulo that index. The reference pool (SOL/USDC, used for USD
pricing) is never downsampled.

```python
def should_snapshot(pool, cycle_index):   # SamplingStrategy.should_snapshot
    # NEVER snapshot:
    if pool.status == "INACTIVE": return False

    # ALWAYS snapshot:
    if pool.status == "ACTIVE": return True
    if pool.is_reference_pool: return True
    
    # SAMPLE based on maturity:
    if pool.status == "EARLY_COOLDOWN":
        return (cycle_index % 4) == 0    # ~60s intervals
    
    if pool.status == "LATE_COOLDOWN":
        return (cycle_index % 20) == 0   # ~300s intervals
    
    return True  # Default safe
```

### Sparse writes

A sampled pool gets a complete row with its accumulated metrics. A skipped
pool gets no database write; its metrics keep accumulating in memory.
EARLY pools therefore get 1 row per minute instead of 4 rows. LATE_COOLDOWN
lasts about one minute (`LATE_COOLDOWN_DURATION_MINUTES` = 1), so a LATE
pool gets at most one snapshot before it goes INACTIVE.

Dense writes, a row for every pool every cycle, were rejected: skipped
pools would write metrics but retain old prices, which is more complex and
saves no storage. Writing empty rows would save only RPC calls; sparse
writes save 75% of database storage and I/O as well.

### Cycle index persistence

Persisting the cycle index prevents synchronised sampling after restarts:

```python
# On startup:
val = get_pipeline_state_value("rpc:cycle_index")
if val and str(val).isdigit():
    cycle_index = int(val)
else:
    # Randomize phase based on late interval
    cycle_index = random.randint(0, max(1, SAMPLE_LATE_EVERY_M) - 1)

# Every 10 cycles:
set_pipeline_state_value("rpc:cycle_index", str(cycle_index))
```

## How it works

At startup:

1. Load cycle_index from pipeline_state (or random if first run)
2. Set reference pool flag in database (one-time migration)
3. Start orchestrator main loop

Every 15-second cycle:

1. **Fetch pools** from DB (ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN)
2. **Apply quote filter** (USDC, USD1, WSOL allowed)
3. **Apply sampling filter** ← KEY STEP
   - Build `pools_sampled` subset using modulo logic
   - Increment skip counters for metrics
4. **Subscribe WebSockets** for `pools_monitored` (ALL pools)
5. **Fetch state** via HTTP RPC for `pools_sampled` only
6. **Calculate** prices/liquidity from fetched state
7. **Write to DB** for `pools_sampled` only (sparse writes)
8. **Increment** cycle_index
9. **Persist** cycle_index every 10 cycles

If the sampling logic crashes, the pipeline falls back safely to sampling
all pools (`FilterStage.process`); WebSocket subscriptions are unaffected. The
implementation also reads config defensively (an unparsable
`SAMPLE_EARLY_EVERY_N` falls back to 4) and ignores metric failures as
non-critical.

At shutdown it persists the final cycle_index, then closes connections.

## Examples

- **New pool lifecycle.** At hour 0 the pool is created and ACTIVE: every
  15s it gets WebSocket events, an HTTP RPC snapshot and a DB write, full
  resolution for ML models. At 30 minutes it ages to EARLY_COOLDOWN:
  WebSocket events every 15s, a snapshot and DB write every 60s, a 75%
  reduction in RPC calls and DB rows. At 60 minutes it matures to
  LATE_COOLDOWN, and about a minute later it goes INACTIVE.
- **Reference pool.** The SOL/USDC pool with status LATE_COOLDOWN and
  is_reference_pool: true still gets a snapshot every cycle, so USD pricing
  never goes stale.
- **Restart.** Without persistence, all pools restart at cycle_index=0 and
  spike together at cycles 0, 20, 40... With persistence the pipeline
  resumes from, for example, cycle_index=12,847 and the load stays
  naturally distributed, with no synchronisation spikes.
- **Volume tracking.** An EARLY pool trades 3 times in one minute, and the
  volume accumulates in memory: += $100 at 0s, += $200 at 20s, += $150 at
  40s. At 60s the snapshot writes volume=$450 to the DB. No trades are lost;
  they are aggregated differently.

## Pitfalls

**Using the wrong list for subscriptions:**
```python
# WRONG - breaks volume tracking:
for pool in pools_sampled:  # Should be pools_monitored!
    await self._tx.add_pool(pool)
```

**Forgetting the reference pool migration:**
```sql
-- MUST run before deployment:
UPDATE pools SET is_reference_pool=true 
WHERE pool_address='58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2';
```
Or apply the Alembic revision `scripts/migrations/versions/reference_pool_20251120.py` (preferred),
or the fallback SQL script `scripts/migrations/20251120_set_reference_pool_sol_usdc.sql`.

**Not handling division by zero:**
```python
# WRONG:
return (cycle_index % n) == 0  # What if n=0?

# RIGHT:
if n <= 0: n = 1
return (cycle_index % n) == 0
```

**Limits of the design.** There is no per-pool frequency override. To
sample a pool more often, keep it in ACTIVE status longer or set
is_reference_pool=true (but only one is allowed); a per-pool sampling
config is future work. Sampled pools may miss brief price spikes, an
acceptable trade-off for the cost savings; activity-triggered snapshots are
future work.

## Configuration

```bash
# Master switches
ENABLE_PER_STATUS_SAMPLING=true        # Feature flag
ENABLE_CYCLE_INDEX_PERSISTENCE=true    # Restart handling

# Sampling intervals (cycles)
SAMPLE_EARLY_EVERY_N=4   # 4 * 15s = 60s
SAMPLE_LATE_EVERY_M=20   # 20 * 15s = 300s
```

Config values load at startup, so changing the intervals requires a
restart; polling config is a possible future enhancement.

## Monitoring and troubleshooting

```promql
# Skip rate by status
rate(helios_rpc_skipped_snapshots_total[5m])

# Verify ACTIVE pools never skipped
helios_rpc_skipped_snapshots_total{status="ACTIVE"}  # Should be 0

# Calculate savings
(sum(rate(helios_rpc_skipped_snapshots_total[1h])) /
 sum(rate(helios_rpc_snapshots_success_total[1h]))) * 100
```

It is working when
`helios_rpc_skipped_snapshots_total{status="EARLY_COOLDOWN"}` increases and
EARLY_COOLDOWN pools have about 60-second timestamp gaps in the database.

| Symptom | Cause and check |
| :-- | :-- |
| EARLY pools are missing recent data | Sparse writes working correctly: EARLY pools only write every minute. Timestamp gaps should be ~60s apart. |
| All pools sample at the same time after a restart | Cycle persistence not enabled or failed. Check ENABLE_CYCLE_INDEX_PERSISTENCE=true and that the pipeline_state table is accessible. |
| Reference pool went stale | Migration not run or failed. Check: `SELECT is_reference_pool FROM pools WHERE pool_address='58oQ...'` |
| Metrics show no skipped pools | Feature might be disabled. Check ENABLE_PER_STATUS_SAMPLING=true and that you have non-ACTIVE pools to skip. |

Also confirm that the metrics endpoint is accessible and that the logs show
no errors about sampling.

### Rollback

```bash
# Disable (requires restart; config is loaded at startup):
export ENABLE_PER_STATUS_SAMPLING=false
# Optionally make sampling degenerate to full by setting intervals to 1
export SAMPLE_EARLY_EVERY_N=1
export SAMPLE_LATE_EVERY_M=1
# Then restart the RPC service so new env vars take effect.
```

## Implementation

- **Config:** `helios/config.py`
- **Metrics:** the skip counter is created in `FilterStage.__init__`
  (`helios/orchestrator/pipeline/stages/filter_stage.py`)
- **Core logic:** the sampling rule is `SamplingStrategy.should_snapshot`
  in `helios/orchestrator/strategies/sampling_strategy.py`. `FilterStage`
  (`helios/orchestrator/pipeline/stages/filter_stage.py`) applies it. Cycle
  index persistence is `CycleState` in
  `helios/orchestrator/state/cycle_state.py`, advanced by `OpsMetricsStage`.
- **Database:** `pools.is_reference_pool` (BOOLEAN) and the
  `pipeline_state` key `rpc:cycle_index`. Operational policy is exactly one
  reference pool; the schema does not enforce it.

## References

- Spec: not distributed "Per-Status State Snapshot Optimization"
- Retro: not distributed "Implementation Results"
- Proto-spec: not distributed "Per-Status Sampling in RPC"
- Code Evidence: not distributed
- Architecture: @doc[da3349d4a7994708] "System Architecture Overview"
- Related: not distributed "RPC vs Legacy Gap Analysis"
