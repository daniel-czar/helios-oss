---
id: 11fc4557732f4570
kind: kb
title: "Unique Trader Windows & HLL — 15s Micro-windows and 24h Rollups"
created: 2025-11-20
updated: 2026-05-04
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

# Knowledge Base – Unique Trader Windows & HLL

## 0. Overview

This KB explains how Helios tracks unique traders per pool over two horizons: 15‑second micro‑windows and a 24‑hour rolling window. It covers design goals, implementation (HLL vs exact sets), safety caps, persistence semantics, and configuration.

Scope: UniqueTraderCollector mechanics and orchestrator attachment. Out of scope: model features using these signals.

---

## 1. Definitions & Terminology
- 15s window — A rolling, per‑pool time bucket capturing activity at 15‑second resolution.
- 24h rollup — Distinct trader count aggregated over the last 24 hours.
- HLL — HyperLogLog, a memory‑efficient sketch for approximate distinct counting.
- Cap — Upper bound on unique addresses stored per 15s window when HLL is off.

---

## 2. Background & Motivation
- Unique trader counts proxy attention and organic activity; they are predictive features and operational signals.
- Two horizons are needed: near‑real‑time (15s) for burstiness and coarse (24h) for sustained interest.
- Memory and throughput must be stable at scale, hence HLL for 24h and safety caps for exact mode.

---

## 3. Core Concepts & Model
- Per‑pool state maintains:
  - current_15s_window (exact set of addresses)
  - rolling_24h_windows (closed 15s windows over the past day)
  - unique_traders_15s (count in current window)
  - unique_traders_24h (either HLL estimate or exact union size)
- 24h calculation modes:
  - HLL ON (preferred): one HLL sketch per pool; memory ~O(1) vs address cardinality.
  - HLL OFF (fallback): exact union across rolling 24h windows + current window (memory grows with traffic).

---

## 4. How It Works (Mechanics)
- Ingestion
  - Subscribe to `logsSubscribe` per pool; filter swap `ray_log`; fetch full transaction; extract fee payer (trader).
  - Update current 15s window and 24h structures.

- 15s window rotation
  - Aligns start to floor(now, 15s). On rotation, moves current window to rolling list and prunes windows older than 24h.
  - Stores exact set of addresses for micro‑window fidelity.

- Cap behavior (when HLL is OFF)
  - If `UNIQUE_TRADER_WINDOW_CAP > 0` and window size ≥ cap, the window is marked `capped`, logs `TRADER_WINDOW_CAPPED` once, and additional addresses are dropped for that window (processed count still increments).
  - Prevents runaway memory; 24h union becomes a lower bound under sustained capping.

- 24h rollup
  - HLL ON: add fee payer to HLL sketch and set `unique_traders_24h = len(sketch)`.
  - HLL OFF: exact union over rolling windows + current window.

- Persistence
  - Periodically (orchestrator trigger), persist closed 15s trader windows to DB (idempotent via in‑memory key: (pool_id, window_start)).
  - Batch write with chunked retry fallback; track errors best‑effort.
  - When HLL is ON, historical window address sets are cleared post‑persist (`addresses_cleared=true`) to reclaim memory; the HLL sketch retains the 24h distinct information.

- Orchestrator Attachment
  - The orchestrator reads `unique_traders_15s`/`24h` and attaches them to snapshots for persistence into `pool_timeseries` (when available).

---

## 5. Configuration
- `USE_HLL_FOR_24H` (bool): enable HLL for 24h distinct counts (preferred). Default True.
- `HLL_ERROR_RATE` (float): HLL relative error (e.g., 0.02). Lower = more memory.
- `UNIQUE_TRADER_WINDOW_CAP` (int): cap per 15s window when HLL is OFF. 0 disables.
- `PERSIST_TRADER_WINDOWS` (bool): persist 15s trader windows to DB (rows with counts, not raw sets). Default False.
- `MEMORY_THRESHOLD_MB` (int): log a warning if internal structures exceed this rough memory estimate.

---

## 6. Pitfalls & Gotchas
- With HLL OFF, caps reduce 24h union accuracy under sustained overflow; use HLL unless debugging exactness.
- Window rotation and pruning rely on local time alignment; ensure monotonic time source.
- Persistence errors are retried in chunks; idempotency set avoids duplication but partial failures may delay visibility.
- HLL availability depends on `hyperloglog` import; collector logs fallback to exact mode if unavailable.

---

## 7. FAQ
- Q: Why HLL for 24h but exact for 15s?  
  A: 15s windows are small and precise micro‑signals; HLL avoids O(N) memory across ~5760 windows/day per pool.

- Q: Does capping affect the model?  
  A: Only when HLL is OFF. With HLL ON, the 24h count remains approximate‑accurate and micro‑windows still reflect bursts.

- Q: What exactly is persisted?  
  A: 15s windows as aggregate rows (counts, not sets). 24h distinct is kept in‑memory for orchestrator attachment.

---

## 8. References
- Collector: `helios/collectors/unique_trader_collector.py`
- Orchestrator attachment: `helios/orchestrator/rpc_pipeline_orchestrator.py` (snapshot assembly)
- Related Proto: not distributed
- Ingestion overview: @doc[2d548152c3f74999]

