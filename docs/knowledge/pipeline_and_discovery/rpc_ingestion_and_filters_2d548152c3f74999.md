---
id: 2d548152c3f74999
kind: kb
title: "RPC Data Ingestion Modes (WebSocket vs HTTP) and Filters"
created: 2025-11-17
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: concept
canon_status: current
summary: "WebSocket-vs-HTTP ingestion modes, filter design, and the trade-offs between latency, cost, and completeness in the live pipeline."
tags: [pipeline, rpc, websocket, ingestion, filter]
projects: [project_helios]
code_paths:
  - helios/providers/
  - helios/collectors/
links:
  - rel: see_also
    id: 11fc4557732f4570
    note: "KB: Unique Trader Windows & HLL"
---

# Knowledge Base – RPC Ingestion & Filters

## 0. Overview

**Summary (1–3 sentences):**  
This KB documents where the current RPC pipeline uses WebSocket subscriptions vs HTTP JSON‑RPC polling, what fields/data are pulled in each path, and where filtering (e.g., Raydium program allow‑lists, quote token allow‑lists, log content filters) are applied.

**Scope:**  
- In scope: Helius/RPC pipeline (orchestrator + collectors).  
- Out of scope: Legacy Solscan HTTP pipeline.

---

## 1. Data Sources by Channel

### 1.1 WebSocket (push)
- Program account updates (Raydium programs):  
  - Creates a programSubscribe per Raydium program ID; emits DiscoveredPool candidates.  
  - Code: helios/collectors/pool_discovery.py:67

- Program logs — Raydium Initialize2 detection (enhanced discovery):  
  - Subscribes to `logsSubscribe` with `mentions=[RAYDIUM_V4_PROGRAM]`. Looks for “initialize2: InitializeInstruction2” in log text; enqueues signatures for validation.  
  - Code: helios/collectors/pool_discovery_enhanced.py:63, helios/collectors/pool_discovery_enhanced.py:95

- Logs per pool — transaction counting:  
  - Subscribes to `logsSubscribe` with `mentions=[pool_id]`; aggregates Tx counts per 15s window.  
  - Code: helios/collectors/tx_counter.py:82–83

- Logs per pool — unique traders:  
  - Subscribes to `logsSubscribe` with `mentions=[pool_id]`; filters for `ray_log` entries that indicate swap; fetches tx for fee payer; aggregates unique traders per 15s and 24h.  
  - Code: helios/collectors/unique_trader_collector.py:101–118
  - See also: @doc[11fc4557732f4570] for HLL vs exact mode, caps, and persistence semantics.

- Logs per pool — volume:  
  - Subscribes to `logsSubscribe` with `mentions=[pool_id]`; parses swap instructions/logs; computes USD volumes and aggregates 15s/24h windows.  
  - Code: helios/collectors/volume_collector.py:60, helios/collectors/volume_collector.py:98–110

Notes: WebSocket helpers are implemented in `WsClient` with `programSubscribe` and `logsSubscribe` wrappers; both support `commitment` and `mentions`/`filters`.  
- Code: helios/providers/ws_client.py:172–219, helios/providers/ws_client.py:220–280

### 1.2 HTTP JSON‑RPC (poll)
- Pool state & vault balances (snapshotter, every 15s):  
  - `getMultipleAccounts([pool_state, base_vault, quote_vault], encoding=base64, commitment=finalized)`; decode reserves; compute price/TVL.  
  - Code: helios/collectors/pool_snapshotter.py:46–74, helios/collectors/pool_snapshotter.py:86–122

- Decoding vault addresses from pool state (context build):  
  - `getAccountInfo(pool_id, encoding=base64)` then parse pool state for vaults.  
  - Code: helios/orchestrator/rpc_pipeline_orchestrator.py:324–333

- Mint decimals backfill (jsonParsed):  
  - `getMultipleAccounts(mints, encoding=jsonParsed)`; extract `parsed.info.decimals`; cache.  
  - Code: helios/orchestrator/rpc_pipeline_orchestrator.py:559–617

- Transaction fetch for traders/volume:  
  - `getTransaction(signature, encoding=jsonParsed, commitment=finalized)` to extract fee payer and enrich swap details.  
  - Code: helios/collectors/unique_trader_collector.py:126–143; helios/collectors/volume_collector.py (uses parser + tx if needed)

- Slot tracking & timing:  
  - `getSlot(processed/finalized)`, `getRecentPerformanceSamples(1)`, `getBlockTime(slot)` (fallback `getBlock`).  
  - Code: helios/providers/slot_tracker.py:33–76, helios/providers/slot_tracker.py:78–117

Notes: HTTP client is `RpcClient` built on `aiohttp`; has retries/backoff.  
- Code: helios/providers/rpc_client.py:73–163, 191–238, 240–257

### 1.3 Enhanced API (Helius)
- Enhanced endpoints are scaffolded but not currently used by RPC collectors (kept for future optimizations like batch parsed tx).  
- Code: helios/providers/helius_client.py:109–160, 189–236

---

## 2. Filters and Where Applied

### 2.1 Program filters (Raydium)
- Configuration source:  
  - Defaults in `constants.py`: Raydium program IDs (`RAYDIUM_PROGRAM_IDS_DEFAULT`) and `RAYDIUM_V4_PROGRAM_DEFAULT`.  
  - AppConfig parses overrides from env: `RAYDIUM_PROGRAM_IDS_RAW`, `RAYDIUM_V4_PROGRAM`.  
  - Code: helios/constants.py:204–239; helios/config.py:498–544 (parsing helpers around program IDs)

- Where applied:  
  - Basic discovery: programSubscribe per program in allow‑list.  
    - Code: helios/collectors/pool_discovery.py:67–79
  - Enhanced discovery: logsSubscribe with `mentions=[RAYDIUM_V4_PROGRAM]` and log content filter (`InitializeInstruction2`).  
    - Code: helios/collectors/pool_discovery_enhanced.py:63–67, 95–101

### 2.2 Quote mint allow‑list (ADR‑103)
- Configuration source:  
  - Defaults: `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [USDC, WSOL, USD1]`.  
  - AppConfig: `MONITOR_ONLY_ALLOWED_QUOTES` (default True) and `ALLOWED_MONITOR_QUOTE_TOKENS` parsed from CSV env.  
  - Code: helios/constants.py:240–260; helios/config.py:410–433

- Where applied:  
  - `PoolFetchStage` filters monitored pools to those where **exactly one** of `token1_address` or `token2_address` is in `ALLOWED_MONITOR_QUOTE_TOKENS` (memecoin↔base‑currency pools), excluding memecoin↔memecoin and base↔base pairs.  
  - Code: helios/orchestrator/pipeline/stages/pool_fetch_stage.py

### 2.3 Log content filters
- Unique traders: require presence of `ray_log` entries; consider swap log types only; exclude system addresses if configured.  
  - Code: helios/collectors/unique_trader_collector.py:112–118, 158–177

- Enhanced discovery: look for “initialize2: InitializeInstruction2” in program logs to detect pool creation tx.  
  - Code: helios/collectors/pool_discovery_enhanced.py:95–101

- Volume: qualifies likely swaps via instruction/log parsing; may align to on‑chain time if enabled.  
  - Code: helios/collectors/volume_collector.py:1–110 (subscribe/enqueue),  and calculators in `volume_calculator.py`

### 2.4 DB‑backed filters and enrichment
- Decimals: prefer DB (`tokens.decimals`), fallback to on‑chain `jsonParsed` for missing mints.  
- Code: helios/orchestrator/rpc_pipeline_orchestrator.py:536–557, 559–617

---

## 3. How It Works (Mechanics)

- Startup: Orchestrator wires clients and collectors, starts WS connection and schedule, then runs 15‑s cycles.  
  - Code: helios/orchestrator/rpc_pipeline_orchestrator.py:104–174

- Discovery:  
  - Basic (WS programSubscribe): enqueues pool candidates on account updates for allowed programs.  
  - Enhanced (WS logsSubscribe + Initialize2 filter): enqueues tx signatures for validation; optional auto‑insert to `pools`.  
  - Code: helios/collectors/pool_discovery.py:67–79; helios/collectors/pool_discovery_enhanced.py:63–101, 178–199

- Per‑pool subscriptions:  
  - TxCounter (WS) for `tx_count_15s`.  
  - UniqueTraderCollector (WS + HTTP getTransaction) for `unique_traders_15s/24h`.  
  - VolumeCollector (WS + HTTP getTransaction + price oracle) for `volume_15s_usd`, `volume_24h_usd`, `buy/sell_volume_15s_usd`.

- Snapshotting (polling):  
  - Every 15s, prefetch and/or call `getMultipleAccounts` to read pool state and vaults; compute prices/TVL; merge per‑pool WS aggregates; persist to DB.  
  - Code: helios/collectors/pool_snapshotter.py:86–122; merge points at helios/orchestrator/rpc_pipeline_orchestrator.py:426–445

- Decimals backfill:  
  - Before building contexts, fetch missing mint decimals via batched `getMultipleAccounts(..., encoding=jsonParsed)`.  
  - Code: helios/orchestrator/rpc_pipeline_orchestrator.py:559–617

---

## 4. Examples & Use Cases

- Add a new Raydium program to monitor: set `RAYDIUM_PROGRAM_IDS_RAW` in env; the Basic discovery collector will subscribe via WS to that program’s accounts.  
- Restrict monitoring to pools where one side is a base‑currency mint (USDC/WSOL/USD1) and the other is a non‑base token: keep `MONITOR_ONLY_ALLOWED_QUOTES=true` (default) and leave `ALLOWED_MONITOR_QUOTE_TOKENS` at its default value.
- Investigate unique trader spikes: check WS logs for `ray_log` frequency and fetch txs for fee payer analysis (UniqueTraderCollector path).

---

## 5. Pitfalls & Gotchas

- Do not label per‑pool metrics in Prometheus; keep per‑pool aggregates persisted in DB; export only overall aggregates to Prometheus (as per spec).
- WS disconnects auto‑resubscribe; ensure `WsClient` desired subscriptions are tracked to survive reconnects.  
  - Code: helios/providers/ws_client.py:262–279
- Enhanced API is currently not used; avoid assuming its availability at runtime without API key.

---

## 7. Fifteen‑Second Snapshot Windows — Detailed Walkthrough

This section validates how the "15‑second snapshot" is constructed from streaming inputs and HTTP polling, and where the 15‑second window boundaries are enforced.

- Scheduling and boundary alignment  
  - The orchestrator aligns cycles to the next 15‑second boundary defined by `HeliusRPC.PIPELINE_INTERVAL_SECONDS` via `_sleep_until_boundary(...)`.  
  - Code: helios/orchestrator/rpc_pipeline_orchestrator.py:649–656; cycle usage at helios/orchestrator/rpc_pipeline_orchestrator.py:183, 202

- Transaction counts (strict windowing)  
  - `TransactionCounter` rotates 15‑second buckets internally on wall‑clock boundaries (same interval). On each rotation, it enqueues completed buckets; the orchestrator drains these at the start of the cycle and aggregates per‑pool `tx_count_15s`.  
  - Code: rotation: helios/collectors/tx_counter.py:121–145; drain: helios/orchestrator/rpc_pipeline_orchestrator.py:246–264; attach: 421–423

- Unique traders and volume (windowing anchored to tx timestamps)  
  - Both collectors maintain a `current_15s_window` whose start is aligned to the nearest 15‑second boundary based on each transaction’s (block) timestamp. Windows rotate when a transaction in a new window arrives.  
  - Unique traders: `_update_15s(...)` aligns using `_align_to_15s` and aggregates fee payers for the window; counts are retrieved on demand via `get_trader_counts(pool_id)` and attached to snapshots.  
    - Code: align/rotate: helios/collectors/unique_trader_collector.py:178–205; read counts: 328–334; attach: helios/orchestrator/rpc_pipeline_orchestrator.py:439–445
  - Volume: `VolumeCalculator` aligns 15‑second windows via `_align_to_15s(current_time)`; `get_pool_volumes(...)` returns current 15s and 24h aggregates for a pool; orchestrator attaches these to snapshots.  
    - Code: align/rotate: helios/calculators/volume_calculator.py:24–56; read: helios/collectors/volume_collector.py:508–517; attach: helios/orchestrator/rpc_pipeline_orchestrator.py:426–438
  - Note: Because rotation for these two is driven by the presence of swaps/tx in the new window, their “current 15s” values reflect the active window at snapshot time (typically just after the boundary). In contrast, `tx_count_15s` always reflects the fully closed, previous window due to the counter’s rotation loop. This hybrid design is acceptable for operational monitoring but should be understood when interpreting near‑boundary snapshots.

- Merge and persist  
  - After WS data attachment, snapshots include: state (vault reserves, price, tvl), `tx_count_15s`, `volume_15s_usd`/`buy`/`sell`, `unique_traders_15s`, and 24h rollups where applicable. These are written in a single batch to `pool_timeseries`.  
  - Code: attach volume/traders: helios/orchestrator/rpc_pipeline_orchestrator.py:426–445; persist: 447–459
  - Defensive detail: when both `tx_counter` and `VolumeCollector` provide a count, orchestrator uses `max(...)` to avoid decreasing counts (435–436).

Optional alignment refinements
- Volume window anchor can be aligned to on‑chain `blockTime` (`VOLUME_ALIGN_TO_BLOCKTIME=true`) to reduce drift vs unique trader windows.  
- Code: helios/collectors/volume_collector.py:33–47


### 2.3 Age gating (post‑discovery activation filter)
- Nature: Not a “discovery filter” but a gating step that controls whether a newly discovered pool becomes ACTIVE for monitoring.  
- When applied: Immediately after enhanced discovery parses Initialize2 and inserts the pool as INACTIVE; a background verifier determines activation.  
- What it checks: Earliest supply issuance via Helius `getTransactionsForAddress` (ascending with `paginationToken`), scanning `mintTo`/`mintToChecked` in top‑level and inner instructions.  
- Classifications: `FRESH`, `OLD`, `UNKNOWN`, `FRESH_UNVERIFIED`, `SUSPICIOUS`. Only non‑OLD/non‑SUSPICIOUS may be activated; transient classes use TTL to retry.  
- Config keys (see `.env`/config.py):  
  - `TOKEN_AGE_THRESHOLD_DAYS`, `MAX_TOKEN_AGE_FETCH_PAGES`, `TOKEN_AGE_MAX_CONCURRENT_REQUESTS`  
  - `TOKEN_AGE_EXPECTED_MINT_POSITION`, `TOKEN_AGE_SUSPICIOUS_MINT_POSITION`  
  - `TOKEN_AGE_TTL_FRESH_SECONDS`, `TOKEN_AGE_TTL_UNKNOWN_SECONDS`, `TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS`  
  - `TOKEN_AGE_GATING_ENABLED` (kill switch; observe‑only when false)  
- Metrics to monitor:  
  - `helios_token_age_classification_total{classification}`  
  - `helios_token_age_pool_decisions_total{decision}` (and “would_*” in observe‑only)  
  - `helios_token_age_verification_seconds`  
  - `helios_token_age_cap_hits_total`  
  - `helios_token_age_blocktime_source_total{source}`  
- Code:  
  - Verifier: helios/collectors/token_age_verifier.py  
  - Integration: helios/collectors/pool_discovery_enhanced.py  
  - Metrics: helios/monitoring/metrics_token_age.py

## 6. References
- Orchestrator wiring: helios/orchestrator/rpc_pipeline_orchestrator.py:120, 141–174
- Quote mint filter (ADR‑103): helios/orchestrator/rpc_pipeline_orchestrator.py:287–295
- Basic discovery (programSubscribe): helios/collectors/pool_discovery.py:67–79
- Enhanced discovery (Initialize2 via logs): helios/collectors/pool_discovery_enhanced.py:63–67, 95–101
- Tx counter (logsSubscribe per pool): helios/collectors/tx_counter.py:82–83
- Unique traders (logsSubscribe + getTransaction): helios/collectors/unique_trader_collector.py:101–118, 126–143
- Volume (logsSubscribe + parsers + price oracle): helios/collectors/volume_collector.py:98–110; calculators/volume_calculator.py:14–56
- Snapshotter (getMultipleAccounts): helios/collectors/pool_snapshotter.py:86–122
- Decimals backfill (jsonParsed): helios/orchestrator/rpc_pipeline_orchestrator.py:559–617
- Slot tracking (getSlot/getBlockTime): helios/providers/slot_tracker.py:51–76, 96–117
- WS client subscribe helpers: helios/providers/ws_client.py:172–219, 220–280
- Age verifier: helios/collectors/token_age_verifier.py
- Age gating integration: helios/collectors/pool_discovery_enhanced.py
- Helius `getTransactionsForAddress` provider documentation
