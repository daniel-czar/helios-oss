---
id: 4900c3562ab14ff5
kind: kb
title: "RPC Operational Parity — Heartbeat, Timestamps & Notifications"
created: 2025-01-20
updated: 2026-11-28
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
    heading: "Core concepts"
  - id: 4900c3562ab14ff5-EX
    key: examples
    heading: "Examples"
  - id: 4900c3562ab14ff5-PG
    key: pitfalls
    heading: "Pitfalls"
---

# RPC operational parity

The RPC pipeline writes three operational signals that the legacy pipeline
wrote as part of its synchronous flow: a persistent heartbeat for liveness
monitoring, per-pool collection timestamps for freshness auditing, and
throttled Telegram notifications for alerting. Together they give
database-queryable operational state while respecting per-status sampling.

The RPC pipeline, optimized for performance and sampling, at first omitted
these signals, which left a monitoring blind spot. The Ops Phase of the RPC
orchestrator restored them without giving up the RPC design. They matter
because external monitoring tools alert on database state, the lifecycle
processor needs accurate timestamps for its state transitions, operators
need SQL-queryable audit trails, and push notifications reduce
mean-time-to-detection for failures.

This page covers the Ops Phase, its interaction with sampling, its
configuration and common operational cases. How the lifecycle processor uses
the timestamps, and the details of per-status sampling, are in
@doc[5f8a3b7c2d9e6a4b] "RPC Lifecycle Processor" and @doc[669d4b2a3cd34443]
"Per-Status Sampling & Split-List Pattern".

## Core concepts

| Signal | What it records | When it updates |
| :-- | :-- | :-- |
| Heartbeat (global liveness) | Key `last_successful_run_timestamp` in the `pipeline_state` table: when the pipeline last completed a cycle successfully | Every 15 s cycle, regardless of activity. It proves the pipeline is running (processing WebSocket events) even with 0 snapshots, independent of data persistence |
| Collection timestamp (pool freshness) | `pools.last_collection_ts`: when data was last persisted for that pool | Only for pools persisted in the cycle, so updates are sparse under per-status sampling |
| Notification (push alerting) | A Telegram message with operational statistics | Throttled by cycle count, not time; fire-and-forget via `asyncio.create_task` |

**Interaction with sampling.** The critical design constraint is that only
pools in the `snapshots` list get timestamp updates. The pipeline follows the
split-list pattern: monitored pools (WebSocket) are kept separate from
snapshot pools (HTTP RPC + DB write).

```python
# Conceptual flow
all_pools = fetch_from_db()           # e.g., 600 pools
pools_monitored = apply_quote_filter() # e.g., 580 pools
pools_sampled = apply_sampling()       # e.g., 150 pools (sampled)

# WebSocket subscriptions: pools_monitored (all 580)
# HTTP RPC calls: pools_sampled (only 150)
# DB writes: pools_sampled (only 150)
# Timestamp updates: pools_sampled (only 150) ← KEY POINT
```

**Non-blocking execution.** The Ops Phase runs post-persistence operations
that update monitoring state outside the critical path:

- database writes use `asyncio.to_thread` (thread pool), which protects the
  event loop from blocking I/O;
- notifications use `asyncio.create_task`: the task is dispatched and never
  awaited;
- defensive try/except: failures are logged but never propagate, so an ops
  failure never crashes the pipeline and the cycle continues normally.

The overhead is minimal: database writes are batched and threaded, typically
<50ms total per cycle.

## How it works

Every 15-second cycle:

1. The main cycle persists snapshots to the database.
2. The Ops Phase begins, after persistence and before metric flushes. The
   post-persist placement ensures that only successfully written data is
   timestamped.
3. Heartbeat write:

   ```python
   now = datetime.now(timezone.utc)
   await asyncio.to_thread(
       db.set_pipeline_state_value,
       "last_successful_run_timestamp",
       now.isoformat(),
       now
   )
   ```

4. Collection timestamps, written from the snapshot list only and stamped
   with blockchain slot time:

   ```python
   if snapshots:  # Only if we persisted something
       addrs = list({s.get("pool_address") for s in snapshots if s.get("pool_address")})
       await asyncio.to_thread(
           db.update_pools_last_collection_ts,
           addrs,
           slot_time  # Blockchain time, not wall clock
       )
   ```

5. Notification check, throttled:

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

Configuration is loaded at startup, so changing the notification interval
needs a restart; polling for changes would be a future enhancement.

## Examples

| Case | Snapshots this cycle | Heartbeat | Collection timestamps |
| :-- | :-- | :-- | :-- |
| High activity: 100 ACTIVE, 200 EARLY, 300 LATE pools | 100 + 50 + 15 = 165 pools | Updated to the current time | The 165 persisted pools are updated; the remaining 435 pools are unchanged |
| Low activity: all 600 pools in LATE_COOLDOWN | ~30 pools (5% sampling) | Still updated, proving liveness | Only those 30 pools; monitoring can query `WHERE last_collection_ts < NOW() - INTERVAL '1 hour'` |
| Empty cycle: sampling skips all pools | 0 (empty list) | Updated anyway (critical) | No updates, since nothing was persisted; `helios_rpc_skipped_snapshots_total` increments |

**Dual-mode operation.** When the legacy and RPC pipelines run
simultaneously, as during the migration, both write the same heartbeat key,
and the last write wins. Sharing the key is intended during the migration:
it represents "any pipeline success". Each pipeline updates the timestamps
of its own processed pools, and notifications may arrive twice, once from
each. These effects are acceptable during the migration.

## Pitfalls

- **Wrong pool list for timestamps.** Update `last_collection_ts` only for
  the pools in the persisted `snapshots` list, never for every monitored pool
  in `pools_monitored`. You cannot force all pools to update their timestamps:
  that would violate sampling semantics and reintroduce the database load
  sampling removed.
- **Blocking the event loop.** A synchronous
  `set_pipeline_state_value("last_successful_run_timestamp", ...)` call
  blocks; run it through `asyncio.to_thread`.
- **Awaiting fire-and-forget work.** `await asyncio.create_task(...)` waits
  for the notification for no reason; call `asyncio.create_task(...)`
  without `await`.

## Monitoring queries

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

To verify that timestamps are updating correctly:

```sql
-- Show pools by last update time
SELECT status, COUNT(*), MAX(last_collection_ts) 
FROM pools 
WHERE status != 'INACTIVE'
GROUP BY status;
```

## Troubleshooting

| Symptom | Check |
| :-- | :-- |
| Heartbeat not updating | Exceptions from the Ops Phase in the logs; database connectivity; that the cycle reaches the post-persist Ops Phase |
| Some pools show stale timestamps | This is correct behavior: only sampled pools update. Check the pool status; LATE pools update every ~5 minutes. Query: `SELECT pool_address, status, last_collection_ts FROM pools WHERE ...` |
| Notifications not sending | `ENABLE_NOTIFICATIONS=true`; Telegram bot token configured and valid; notification errors in the logs |
| Lifecycle processor transitioning active pools | Timestamps feed the lifecycle decision, and a stale `last_collection_ts` makes a pool look abandoned. Ensure the RPC pipeline updates timestamps for active pools |
| Anything else | Correct config values set; sampling working upstream; thread pool not exhausted |

### Emergency disable

To disable notifications entirely:

```bash
export ENABLE_NOTIFICATIONS=false
```

Heartbeat and collection timestamp updates are core ops features by design.
If you need an emergency kill switch for them too, wrap the Ops Phase in a
feature flag as a follow-up change.

## Testing

- Unit: mock the snapshots list with various sizes.
- Integration: a full cycle with sampling enabled.
- Edge: all pools skipped; verify the heartbeat still updates.
- Failure: a database exception does not crash the cycle.

## References

- Not distributed: the specification "RPC Operational Parity &
  Observability" and the implementation retro "Retro: RPC Operational
  Parity".
- Code: `helios/orchestrator/pipeline/stages/ops_metrics_stage.py`
  (`OpsMetricsStage.process`, the post‑persist Ops Phase).
- Database methods: `helios/database/database_handler.py`; DAL:
  `helios/database/pipeline.py` (`PipelineDataAccess.set_pipeline_state_value`,
  `PipelineDataAccess.update_pools_last_collection_ts`).
- Notification helper: `helios/monitoring/monitoring_utils.py`
  (`send_telegram_notification`).
