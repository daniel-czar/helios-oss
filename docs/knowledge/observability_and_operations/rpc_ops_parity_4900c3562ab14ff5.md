---
id: 4900c3562ab14ff5
kind: kb
title: "RPC Operational Parity — Heartbeat, Timestamps & Notifications"
created: 2025-01-20
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
summary: "Operational parity checks and rollout expectations for the RPC pipeline: heartbeat, timestamp handling, notifications."
tags: [rpc, parity, ops, heartbeat, observability]
projects: [project_helios]
code_paths:
  - helios/monitoring/
  - helios/orchestrator/
links:
  - rel: see_also
    id: 669d4b2a3cd34443
    note: "KB: Per-Status Sampling & Split-List Pattern"
  - rel: see_also
    id: 5f8a3b7c2d9e6a4b
    note: "KB: RPC Lifecycle Processor"

anchors:
  - id: 4900c3562ab14ff5-CO
    key: concepts
    heading: "3. Core Concepts & Model"
  - id: 4900c3562ab14ff5-EX
    key: examples
    heading: "5. Examples & Use Cases"
  - id: 4900c3562ab14ff5-PG
    key: pitfalls
    heading: "6. Pitfalls & Gotchas"
---

# Knowledge Base – RPC Operational Parity Features

## 0. Overview

**Summary:**  
The RPC pipeline implements three operational parity features to match legacy observability: a persistent heartbeat for liveness monitoring, per-pool collection timestamps for freshness auditing, and throttled Telegram notifications for proactive alerting. These features work together to provide database-queryable operational state while respecting the per-status sampling optimization.

**Scope:**  
This KB covers the "Ops Phase" added to the RPC orchestrator, its interaction with sampling, configuration options, and common operational scenarios.

**Non-goals:**  
This KB does not cover the lifecycle processor's use of timestamps or the details of per-status sampling (see linked KBs).

---

## 1. Definitions & Terminology

- **Heartbeat** — A timestamp in `pipeline_state` table showing when the pipeline last completed a cycle successfully
- **Collection Timestamp** — Pool-specific `last_collection_ts` showing when data was last persisted for that pool
- **Ops Phase** — Post-persistence operations that update monitoring state without blocking the critical path
- **Split-List Pattern** — Separation of monitored pools (WebSocket) from snapshot pools (HTTP RPC + DB write)
- **Fire-and-Forget** — Async pattern where we dispatch a task without awaiting its completion

---

## 2. Background & Context

The legacy pipeline naturally wrote operational signals as part of its synchronous flow. The RPC pipeline, optimized for performance and sampling, initially omitted these signals, creating a monitoring blind spot. The Ops Phase was added to restore these capabilities while preserving the architectural benefits of the RPC design.

**Why it matters:**
- External monitoring tools rely on database state for alerting
- The lifecycle processor needs accurate timestamps to make state transition decisions
- Operators need SQL-queryable audit trails
- Push notifications reduce mean-time-to-detection for failures

---

## 3. Core Concepts & Model

### The Three Pillars of Ops Parity

```
1. Heartbeat (Global Liveness)
   └── Updates every 15s regardless of activity
   └── Proves the pipeline is running even with 0 snapshots
   └── Key: "last_successful_run_timestamp"

2. Collection Timestamps (Pool Freshness)
   └── Updates only for pools that were persisted
   └── Respects per-status sampling (sparse updates)
   └── Column: pools.last_collection_ts

3. Notifications (Push Alerting)
   └── Throttled by cycle count (not time)
   └── Includes operational statistics
   └── Fire-and-forget via asyncio.create_task
```

### Interaction with Sampling

The critical design constraint: only pools in the `snapshots` list get timestamp updates.

```python
# Conceptual flow
all_pools = fetch_from_db()           # e.g., 600 pools
pools_allowed = apply_quote_filter()   # e.g., 580 pools
pools_to_snapshot = apply_sampling()   # e.g., 150 pools (sampled)

# WebSocket subscriptions: pools_allowed (all 580)
# HTTP RPC calls: pools_to_snapshot (only 150)
# DB writes: pools_to_snapshot (only 150)
# Timestamp updates: pools_to_snapshot (only 150) ← KEY POINT
```

### Non-Blocking Execution Model

All ops features run outside the critical path:
- Database writes use `asyncio.to_thread` (thread pool)
- Notifications use `asyncio.create_task` (fire-and-forget)
- Failures are logged but never propagate

---

## 4. How It Works (Mechanics)

### Execution Flow (every 15-second cycle)

1. **Main Cycle Completes** - Snapshots persisted to database
2. **Ops Phase Begins** - After persistence, before metric flushes
3. **Heartbeat Write**
   ```python
   now = datetime.now(timezone.utc)
   await asyncio.to_thread(
       db.set_pipeline_state_value,
       "last_successful_run_timestamp",
       now.isoformat(),
       now
   )
   ```

4. **Collection Timestamps**
   ```python
   if snapshots:  # Only if we persisted something
       addrs = list({s.get("pool_address") for s in snapshots if s.get("pool_address")})
       await asyncio.to_thread(
           db.update_pools_last_collection_ts,
           addrs,
           slot_time  # Blockchain time, not wall clock
       )
   ```

5. **Notification Check** (throttled)
   ```python
   if ENABLE_NOTIFICATIONS and (cycle_index % NOTIFICATION_INTERVAL == 0):
       asyncio.create_task(send_telegram_notification(msg, config))
   ```

### Configuration

```bash
# Environment variables
ENABLE_NOTIFICATIONS=false       # Master switch for Telegram (config.py)
NOTIFICATION_INTERVAL=120        # Every 120 cycles = ~30 minutes at 15s/cycle (config.py)
TELEGRAM_BOT_TOKEN=...           # Required when notifications enabled
TELEGRAM_CHAT_ID=...             # Required when notifications enabled
```

---

## 5. Examples & Use Cases

### Example A: High Activity Period
**Scenario:** 100 ACTIVE pools, 200 EARLY, 300 LATE
**Behavior:**
- Cycle snapshots: 100 + 50 + 15 = 165 pools
- Heartbeat: Updates to current time
- Timestamps: 165 pools get `last_collection_ts = now`
- Remaining 435 pools: timestamps unchanged

### Example B: Low Activity Period
**Scenario:** All 600 pools in LATE_COOLDOWN status
**Behavior:**
- Cycle snapshots: ~30 pools (5% sampling)
- Heartbeat: Still updates (proves liveness)
- Timestamps: Only those 30 pools updated
- Monitoring: Can query `WHERE last_collection_ts < NOW() - INTERVAL '1 hour'`

### Example C: Empty Cycle
**Scenario:** Sampling skips all pools this cycle
**Behavior:**
- Snapshots: 0 (empty list)
- Heartbeat: Updates anyway (critical!)
- Timestamps: No updates (nothing persisted)
- Metrics: `helios_rpc_skipped_snapshots_total` increments

### Example D: Dual-Mode Operation
**Scenario:** Both legacy and RPC running simultaneously
**Behavior:**
- Heartbeat: Last-write-wins (both update same key)
- Timestamps: Each updates its own processed pools
- Notifications: May duplicate (one from each)
- Resolution: Acceptable during migration

---

## 6. Pitfalls & Gotchas

### Critical Issues

**❌ Using wrong pool list for timestamps:**
```python
# WRONG - Updates all monitored pools
await db.update_pools_last_collection_ts(pools_allowed, now)

# RIGHT - Only update persisted pools
addrs = [s["pool_address"] for s in snapshots]
await db.update_pools_last_collection_ts(addrs, now)
```

**❌ Blocking the event loop:**
```python
# WRONG - Synchronous call blocks
self.db.set_pipeline_state_value("last_successful_run_timestamp", ...)

# RIGHT - Thread pool execution
await asyncio.to_thread(self.db.set_pipeline_state_value, ...)
```

**❌ Awaiting fire-and-forget operations:**
```python
# WRONG - Unnecessary waiting
await asyncio.create_task(send_telegram_notification(...))

# RIGHT - True fire-and-forget
asyncio.create_task(send_telegram_notification(...))
```

### Common Issues

**"Heartbeat not updating"**
- Check for exceptions in ops phase
- Verify database connectivity
- Ensure cycle is reaching the post-persist Ops Phase

**"Some pools show stale timestamps"**
- This is correct behavior! Only sampled pools update
- Check pool status: LATE pools update every ~5 minutes
- Query: `SELECT pool_address, status, last_collection_ts FROM pools WHERE ...`

**"Notifications not sending"**
- Verify `ENABLE_NOTIFICATIONS=true`
- Check Telegram bot token configured
- Look for notification errors in logs

**"Lifecycle processor transitioning active pools"**
- Timestamps feed the lifecycle decision
- If `last_collection_ts` is stale, pool appears abandoned
- Solution: Ensure RPC updates timestamps for active pools

---

## 7. FAQ

**Q: Why does heartbeat update even with 0 snapshots?**  
A: The pipeline is still running (WebSocket events processing). Heartbeat proves liveness independent of data persistence.

**Q: Can I force all pools to update timestamps?**  
A: No, this would violate sampling semantics and reintroduce the DB load we optimized away. Only persisted data gets timestamp updates.

**Q: What happens if notification fails?**  
A: Nothing. It's fire-and-forget with try/except wrapping. The cycle continues normally.

**Q: How do I verify timestamps are updating correctly?**  
A: Query the database:
```sql
-- Show pools by last update time
SELECT status, COUNT(*), MAX(last_collection_ts) 
FROM pools 
WHERE status != 'INACTIVE'
GROUP BY status;
```

**Q: Can I change notification interval without restart?**  
A: No, config is loaded at startup. Future enhancement could poll for changes.

**Q: What's the performance impact?**  
A: Minimal. DB writes are batched and threaded. Typically <50ms total overhead per cycle.

**Q: Should legacy and RPC share the heartbeat key?**  
A: Yes, during migration. The key represents "any pipeline success" which is the desired semantic.

---

## 8. Configuration & Operations

### Monitoring Queries

```sql
-- Pipeline liveness check
SELECT value, (NOW() - value::timestamptz) as age 
FROM pipeline_state 
WHERE key = 'last_successful_run_timestamp';

-- Pools not updated recently
SELECT pool_address, status, last_collection_ts
FROM pools
WHERE status != 'INACTIVE'
  AND last_collection_ts < NOW() - INTERVAL '1 hour'
ORDER BY last_collection_ts;

-- Sampling effectiveness
SELECT 
  status,
  COUNT(*) as pool_count,
  COUNT(CASE WHEN last_collection_ts > NOW() - INTERVAL '5 minutes' THEN 1 END) as recent
FROM pools
WHERE status != 'INACTIVE'
GROUP BY status;
```

### Troubleshooting Checklist

1. ✓ Ops phase exceptions in logs?
2. ✓ Database connection healthy?
3. ✓ Correct config values set?
4. ✓ Sampling working correctly upstream?
5. ✓ Thread pool not exhausted?
6. ✓ Telegram bot token valid?

### Emergency Disable

To disable notifications entirely:
```bash
export ENABLE_NOTIFICATIONS=false
```
Heartbeat and collection timestamp updates are core ops features by design. If you need an emergency kill switch for these too, wrap the Ops Phase in a feature flag as a follow‑up change.

---

## 9. Implementation Details

### Code Location
- Implementation: `helios/orchestrator/rpc_pipeline_orchestrator.py` (post‑persist Ops Phase in `_run_cycle()`)
- Database methods: `helios/database/database_handler.py`
- Notification helper: `helios/monitoring/monitoring_utils.py:533`

### Key Design Decisions
1. **Post-persist placement** - Ensures we only timestamp successfully written data
2. **Thread pool for DB** - Protects event loop from blocking I/O
3. **Create_task for notifications** - True async fire-and-forget
4. **Defensive try/except** - Ops failures never crash pipeline
5. **Snapshot list only** - Maintains sampling semantics

### Testing Considerations
- Unit test: Mock snapshots list with various sizes
- Integration test: Full cycle with sampling enabled
- Edge test: All pools skipped, verify heartbeat still updates
- Failure test: DB exception doesn't crash cycle

---

## 10. References

- Implementation: not distributed "Retro: RPC Operational Parity"
- Specification: not distributed "RPC Operational Parity & Observability"
- Related: @doc[669d4b2a3cd34443] "Per-Status Sampling & Split-List Pattern"
- Related: @doc[5f8a3b7c2d9e6a4b] "RPC Lifecycle Processor"
- Code: `helios/orchestrator/rpc_pipeline_orchestrator.py` (Ops Phase in `_run_cycle()`)
- DAL: `helios/database/pipeline.py:961,1100`

