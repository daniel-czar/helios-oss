---
id: 669d4b2a3cd34443
kind: kb
title: "Per-Status Sampling & Split-List Pattern in RPC Pipeline"
created: 2025-01-20
updated: 2026-05-04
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
    heading: "3. Core Concepts & Model"
  - id: 669d4b2a3cd34443-EX
    key: examples
    heading: "5. Examples & Use Cases"
  - id: 669d4b2a3cd34443-PG
    key: pitfalls
    heading: "6. Pitfalls & Gotchas"
---

# Knowledge Base — Per-Status Sampling & Split-List Pattern

## 0. Overview

**Summary:**  
The RPC pipeline implements selective state snapshot reduction for mature pools (EARLY_COOLDOWN, LATE_COOLDOWN) to reduce HTTP RPC costs by 75-95% while maintaining continuous WebSocket event monitoring. This KB explains the Split-List pattern, sparse database writes, cycle persistence, and common operational scenarios.

**Scope:**  
This KB covers the sampling logic, architectural patterns, configuration, monitoring, and troubleshooting for the per-status sampling feature in the RPC data pipeline.

**Non-goals:**  
This KB does not cover the underlying RPC/WebSocket infrastructure, pool lifecycle transitions, or ML model predictions.

---

## 1. Definitions & Terminology

- **Split-List Pattern** — Architectural pattern separating pools into two lists: one for WebSocket subscriptions (all pools), another for HTTP RPC snapshots (sampled subset)
- **Sparse Writes** — Database write strategy where rows are only written when pools are sampled, not every cycle
- **Dense Writes** — Alternative where every pool gets a DB row every cycle (not used)
- **State Snapshot** — HTTP RPC fetch of pool reserves/prices via getMultipleAccounts
- **Event Monitoring** — Continuous WebSocket subscription tracking transactions/volume
- **Cycle Index** — Monotonic counter incrementing every 15 seconds, used for modulo sampling
- **Reference Pool** — Critical pool (SOL/USDC) used for USD pricing, never downsampled

---

## 2. Background & Context

**Problem Evolution:**
1. **Legacy (Solscan):** Pull-based API with natural sampling (60s EARLY, 300s LATE)
2. **Initial RPC:** Uniform 15s snapshots for all pools → excessive costs
3. **Optimization:** Recognized WebSocket (fixed cost) vs HTTP RPC (metered) distinction
4. **Solution:** Decouple event monitoring from state collection

**Cost Model:**
- **WebSocket:** Fixed monthly cost, continuous event stream, must process all
- **HTTP RPC:** Metered per request ($X per million calls), primary cost driver
- **Database:** Storage per row, I/O operations

**Key Insight:** WebSocket handlers accumulate metrics in memory continuously. We only need periodic HTTP RPC snapshots to checkpoint prices/reserves.

---

## 3. Core Concepts & Model

### The Split-List Pattern

```python
# Traditional approach (expensive):
for pool in all_pools:
    subscribe_websocket(pool)     # Fixed cost
    fetch_state_rpc(pool)          # Metered cost - EVERY pool
    write_to_db(pool)              # Storage cost - EVERY pool

# Split-List approach (optimized):
pools_allowed = get_all_pools()
pools_to_snapshot = apply_sampling_filter(pools_allowed)

for pool in pools_allowed:         # ALL pools
    subscribe_websocket(pool)       # Preserves metrics

for pool in pools_to_snapshot:     # SUBSET only
    fetch_state_rpc(pool)          # Reduced by 75-95%
    write_to_db(pool)              # Sparse writes
```

### Sampling Logic

```python
def _should_snapshot(pool, cycle_index):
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

### Sparse vs Dense Writes

**Sparse Writes (Implemented):**
- Pool sampled → Write complete row with accumulated metrics
- Pool skipped → NO database write, metrics accumulate in memory
- Result: LATE pools get 1 row per 5 minutes instead of 20 rows

**Dense Writes (Not Used):**
- Every cycle writes a row for every pool
- Skipped pools would write metrics but retain old prices
- More complex, no storage savings

### Cycle Index Persistence

Prevents synchronized sampling after restarts:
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

---

## 4. How It Works (Mechanics)

### Startup Sequence
1. Load cycle_index from pipeline_state (or random if first run)
2. Set reference pool flag in database (one-time migration)
3. Start orchestrator main loop

### Every 15-Second Cycle
1. **Fetch pools** from DB (ACTIVE, EARLY_COOLDOWN, LATE_COOLDOWN)
2. **Apply quote filter** (USDC, USD1, WSOL allowed)
3. **Apply sampling filter** ← KEY STEP
   - Build `pools_to_snapshot` subset using modulo logic
   - Increment skip counters for metrics
4. **Subscribe WebSockets** for `pools_allowed` (ALL pools)
5. **Fetch state** via HTTP RPC for `pools_to_snapshot` only
6. **Calculate** prices/liquidity from fetched state  
7. **Write to DB** for `pools_to_snapshot` only (sparse writes)
8. **Increment** cycle_index
9. **Persist** cycle_index every 10 cycles

### Shutdown
1. Persist final cycle_index
2. Close connections

---

## 5. Examples & Use Cases

### Example A: New Pool Lifecycle
**Hour 0:** Pool created → Status: ACTIVE
- Every 15s: WebSocket events + HTTP RPC snapshot + DB write
- Full resolution data for ML models

**Hour 1.5:** Pool ages → Status: EARLY_COOLDOWN  
- Every 15s: WebSocket events processed
- Every 60s: HTTP RPC snapshot + DB write
- 75% reduction in RPC calls and DB rows

**Hour 8.5:** Pool matures → Status: LATE_COOLDOWN
- Every 15s: WebSocket events processed
- Every 300s: HTTP RPC snapshot + DB write
- 95% reduction in RPC calls and DB rows

### Example B: Reference Pool Protection
**SOL/USDC Pool:** Status: LATE_COOLDOWN, is_reference_pool: true
- Despite LATE status, gets snapshot EVERY cycle
- Ensures USD pricing never goes stale
- One-time migration:
  - Alembic: `scripts/migrations/versions/reference_pool_20251120.py`
  - Fallback SQL: `scripts/migrations/20251120_set_reference_pool_sol_usdc.sql`

### Example C: Restart Behavior
**Without persistence:**
- All pools restart at cycle_index=0
- Synchronized spikes at cycles 0, 20, 40...

**With persistence:**
- Resumes from cycle_index=12,847
- Load naturally distributed
- No synchronization spikes

### Example D: Volume Tracking
**LATE pool with 3 trades in 5 minutes:**
- Minute 0: Trade 1 → volume += $100 (in memory)
- Minute 2: Trade 2 → volume += $200 (in memory)
- Minute 4: Trade 3 → volume += $150 (in memory)
- Minute 5: Snapshot → DB write with volume=$450
- No trades lost, just aggregated differently

---

## 6. Pitfalls & Gotchas

### Critical Mistakes

**❌ Using wrong list for subscriptions:**
```python
# WRONG - breaks volume tracking:
for pool in pools_to_snapshot:  # Should be pools_allowed!
    await self._tx.add_pool(pool)
```

**❌ Forgetting reference pool migration:**
```sql
-- MUST run before deployment:
UPDATE pools SET is_reference_pool=true 
WHERE pool_address='58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2';
```
Or apply the Alembic revision `scripts/migrations/versions/reference_pool_20251120.py` (preferred),
or the fallback SQL script `scripts/migrations/20251120_set_reference_pool_sol_usdc.sql`.

**❌ Not handling division by zero:**
```python
# WRONG:
return (cycle_index % n) == 0  # What if n=0?

# RIGHT:
if n <= 0: n = 1
return (cycle_index % n) == 0
```

### Common Issues

**"Why are LATE pools missing recent data?"**
- This is sparse writes working correctly
- LATE pools only write every 5 minutes
- Check timestamp gaps: should be ~300s apart

**"All pools sample at the same time after restart"**
- Cycle persistence not enabled or failed
- Check ENABLE_CYCLE_INDEX_PERSISTENCE=true
- Verify pipeline_state table is accessible

**"Reference pool went stale"**
- Migration not run or failed
- Check: `SELECT is_reference_pool FROM pools WHERE pool_address='58oQ...'`

**"Metrics show no skipped pools"**
- Feature might be disabled
- Check ENABLE_PER_STATUS_SAMPLING=true
- Verify you have non-ACTIVE pools to skip

---

## 7. FAQ

**Q: Can I change sampling intervals without restart?**  
A: No, currently requires restart. Config values are loaded at startup. Future enhancement could poll config.

**Q: What happens to WebSocket data during skipped cycles?**  
A: WebSocket events are ALWAYS processed. Volume, transaction counts, and trader metrics accumulate in memory and get written on the next sampled cycle.

**Q: How much does this actually save?**  
A: For typical 600-pool setup (100 ACTIVE, 200 EARLY, 300 LATE):
- HTTP RPC calls: 75% reduction
- Database storage: 75% reduction  
- Monthly cost: $2000+ savings on Helius

**Q: Can I force a specific pool to higher frequency?**  
A: Currently no per-pool override. Options:
- Keep important pools in ACTIVE status longer
- Set is_reference_pool=true (but only one allowed)
- Future: per-pool sampling config

**Q: What if sampling logic crashes?**  
A: Safe fallback to sampling all pools (line 378). WebSocket subscriptions are unaffected.

**Q: Why sparse writes instead of writing empty rows?**  
A: Sparse writes save 75% database storage and I/O. Empty rows would only save RPC calls, not storage.

**Q: How do I verify it's working?**  
A: Check these indicators:
- Prometheus: `helios_rpc_skipped_snapshots_total` increasing
- Logs: `CYCLE_SUMMARY` shows `allowed > sampled`
- Database: LATE pools have 5-minute timestamp gaps

**Q: What about peak price detection?**  
A: Current implementation may miss brief price spikes in LATE pools. Acceptable trade-off for cost savings. Future: activity-triggered snapshots.

---

## 8. Configuration & Operations

### Environment Variables
```bash
# Master switches
ENABLE_PER_STATUS_SAMPLING=true        # Feature flag
ENABLE_CYCLE_INDEX_PERSISTENCE=true    # Restart handling

# Sampling intervals (cycles)
SAMPLE_EARLY_EVERY_N=4   # 4 * 15s = 60s
SAMPLE_LATE_EVERY_M=20   # 20 * 15s = 300s
```

### Monitoring
```promql
# Skip rate by status
rate(helios_rpc_skipped_snapshots_total[5m])

# Verify ACTIVE pools never skipped
helios_rpc_skipped_snapshots_total{status="ACTIVE"}  # Should be 0

# Calculate savings
(sum(rate(helios_rpc_skipped_snapshots_total[1h])) /
 sum(rate(helios_rpc_snapshots_success_total[1h]))) * 100
```

### Troubleshooting Checklist
1. ✓ Reference pool migration executed?
2. ✓ ENABLE_PER_STATUS_SAMPLING=true?
3. ✓ Pools exist in EARLY/LATE status?
4. ✓ Cycle persistence working? (check pipeline_state)
5. ✓ Metrics endpoint accessible?
6. ✓ No errors in logs about sampling?

### Rollback Procedure
```bash
# Disable (requires restart; config is loaded at startup):
export ENABLE_PER_STATUS_SAMPLING=false
# Optionally make sampling degenerate to full by setting intervals to 1
export SAMPLE_EARLY_EVERY_N=1
export SAMPLE_LATE_EVERY_M=1
# Then restart the RPC service so new env vars take effect.
```

---

## 9. Implementation Details

### Key Code Locations
- **Config:** `helios/config.py`
- **Metrics:** `helios/orchestrator/metrics.py`
- **Core Logic:** `helios/orchestrator/rpc_pipeline_orchestrator.py`
  - Split-list pattern and sampling logic in `_run_cycle()` and `_should_snapshot()`
  - Cycle index persistence in `start()`, `stop()`, and end-of-cycle logic

### Database Elements
- **Table:** `pools.is_reference_pool` (BOOLEAN)
- **Table:** `pipeline_state` key `rpc:cycle_index`
- **Operational policy:** Exactly one reference pool should be set (not currently schema-enforced)

### Migrations
- Alembic: `scripts/migrations/versions/reference_pool_20251120.py`
- Fallback SQL: `scripts/migrations/20251120_set_reference_pool_sol_usdc.sql`

### Defensive Programming Patterns
```python
# Pattern 1: Safe config access
try:
    n = int(getattr(self.config, "SAMPLE_EARLY_EVERY_N", 4))
except Exception:
    n = 4

# Pattern 2: Fallback on error
try:
    pools_to_snapshot = apply_filter(pools)
except Exception:
    pools_to_snapshot = pools  # Safe fallback

# Pattern 3: Silent metric failures
try:
    self.metrics.counter.inc()
except Exception:
    pass  # Non-critical, continue
```

---

## 10. References

- Spec: not distributed "Per-Status State Snapshot Optimization"
- Retro: not distributed "Implementation Results"
- Proto-spec: not distributed "Per-Status Sampling in RPC"
- Code Evidence: not distributed
- Architecture: @doc[da3349d4a7994708] "System Architecture Overview"
- Related: not distributed "RPC vs Legacy Gap Analysis"
