---
id: 11fc4557732f4570
kind: kb
title: "Unique Trader Windows & HLL — 15s Micro-windows and 24h Rollups"
created: 2025-11-20
updated: 2026-11-28
domain: technical
subsystem: prediction_and_models
doc_role: concept
canon_status: current
summary: "Unique-trader feature construction over 15-second micro-windows and 24-hour rolling rollups; HLL vs exact-set trade-offs, safety caps, persistence semantics."
tags: [trader, hll, window, feature, rollup]
projects: [project_helios]
code_paths:
  - helios/collectors/unique_trader_collector.py
  - helios/database/pipeline.py
links:
  - rel: see_also
    id: 2d548152c3f74999
    note: "KB: RPC Ingestion & Filters (pipeline overview)"
---

# Unique trader windows and HLL

Helios counts unique traders per pool over two horizons: 15-second
micro-windows for burstiness and a rolling 24-hour window for sustained
interest. The counts proxy attention and organic activity, and serve as
predictive features and operational signals. The collector can compute the
24-hour count with HyperLogLog (HLL), but `AppConfig` hard-codes HLL off, so
the count runs in exact mode with a per-window safety cap.

This page covers `UniqueTraderCollector` and how the orchestrator attaches
the counts. Model features built on them are out of scope.

## Per-pool state

- `current_15s_window`: exact set of addresses in the current window
- `rolling_24h_windows`: closed 15-second windows of the past day
- `unique_traders_15s`: count in the current window
- `unique_traders_24h`: HLL estimate or exact union size

The 24-hour count has two modes:

- **HLL on:** one sketch per pool; memory about O(1) in address
  cardinality.
- **HLL off (the mode `AppConfig` sets):** exact union of the rolling windows
  and the current window; memory grows with traffic.

The 15-second windows stay exact because they are small, precise
micro-signals; HLL avoids O(N) memory across about 5760 windows per pool per
day.

## How it works

- **Ingestion.** Subscribe to `logsSubscribe` per pool, filter swap
  `ray_log`, fetch the full transaction and take the fee payer as the
  trader; then update the current window and the 24-hour structures.
- **Rotation.** Window starts align to floor(now, 15s). On rotation the
  current window joins the rolling list and windows older than 24 hours are
  pruned.
- **Cap (HLL off only).** If `UNIQUE_TRADER_WINDOW_CAP > 0` and a window
  reaches the cap, the window is marked `capped`, `TRADER_WINDOW_CAPPED` is
  logged once, and further addresses for it are dropped (the processed count
  still increments). This bounds memory; under sustained capping the 24-hour
  union becomes a lower bound. Capping affects the model only when HLL is
  off; with HLL on, the 24-hour count stays approximately accurate and
  micro-windows still show bursts.
- **24-hour rollup.** HLL on: add the fee payer to the sketch and set
  `unique_traders_24h = len(sketch)`. HLL off: exact union over the rolling
  windows plus the current window.
- **Persistence.** When `PERSIST_TRADER_WINDOWS` is true (see
  Configuration), closed 15-second windows are written on an orchestrator
  trigger as aggregate rows (counts, not sets), idempotent through an
  in-memory key `(pool_id, window_start)`, in batches with a chunked retry
  fallback; errors are tracked best-effort. With HLL on, persisted windows'
  address sets are then cleared (`addresses_cleared=true`); the sketch keeps
  the 24-hour distinct information.
- **Attachment.** The orchestrator reads `unique_traders_15s` and
  `unique_traders_24h` and attaches them to snapshots persisted into
  `pool_timeseries` when available. The collector keeps the 24-hour count
  in memory; the orchestrator attaches it to snapshots.

## Configuration

| Setting | Type | Meaning |
| :-- | :-- | :-- |
| `USE_HLL_FOR_24H` | bool | HLL for the 24-hour count. Hard-coded False in `AppConfig` (`helios/config.py`); no environment variable sets it. |
| `HLL_ERROR_RATE` | float | HLL relative error, e.g. 0.02; lower costs more memory. |
| `UNIQUE_TRADER_WINDOW_CAP` | int | Per-window cap when HLL is off; 0 disables it. Default 2000. |
| `PERSIST_TRADER_WINDOWS` | bool | Persist 15-second trader windows (count rows, not raw sets). Hard-coded False in `AppConfig`; no environment variable sets it. |
| `MEMORY_THRESHOLD_MB` | int | Warn when internal structures exceed this rough memory estimate. |

## Pitfalls

- With HLL off, caps reduce 24-hour accuracy under sustained overflow;
  turning HLL on means changing `AppConfig`.
- Rotation and pruning rely on local time alignment; use a monotonic time
  source.
- Persistence retries in chunks. The idempotency set prevents duplicates,
  but partial failures can delay visibility.
- HLL needs the `hyperloglog` import; without it the collector logs the
  fallback and uses exact mode.

## References

- Collector: `helios/collectors/unique_trader_collector.py`
- Orchestrator attachment: `helios/orchestrator/pipeline/stages/persistence_stage.py`
  (`PersistenceStage.process`)
- Related proto: not distributed
- Ingestion overview: @doc[2d548152c3f74999]
