---
id: 2d548152c3f74999
kind: kb
title: "RPC Data Ingestion Modes (WebSocket vs HTTP) and Filters"
created: 2025-11-17
updated: 2026-12-01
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

# RPC ingestion and filters

The Helius/RPC pipeline (orchestrator and collectors) takes some data from
WebSocket subscriptions and some from HTTP JSON-RPC polling. This page lists
what each path pulls and where filtering applies: Raydium program
allow-lists, quote token allow-lists and log content filters. The legacy
Solscan HTTP pipeline is out of scope.

## WebSocket (push)

- **Program account updates (Raydium programs).** One programSubscribe per
  program ID; emits DiscoveredPool candidates.
  Code: `helios/collectors/pool_discovery.py` (`PoolDiscoveryCollector.start`)
- **Program logs: pool-creation detection (enhanced discovery).**
  `logsSubscribe` with `mentions=[program_id]` for each program in the
  enhanced registry (Raydium V4, Raydium CPMM and PumpSwap by default). For
  Raydium V4 it looks for "initialize2: InitializeInstruction2" in the log
  text; the other programs have their own log indicators. It enqueues the
  signatures for validation.
  Code: `helios/collectors/pool_discovery_enhanced.py`
  (`EnhancedPoolDiscoveryCollector.__init__`, `.start`)
- **Logs per pool: transaction counting.** `logsSubscribe` with
  `mentions=[pool_id]`; aggregates tx counts per 15s window.
  Code: `helios/collectors/tx_counter.py` (`TransactionCounter.add_pool`)
- **Logs per pool: unique traders.** `logsSubscribe` with
  `mentions=[pool_id]`; keeps `ray_log` entries that indicate a swap
  (PumpSwap and Raydium CPMM pools qualify by vault balance deltas instead),
  fetches the transaction for the fee payer, and aggregates unique traders
  per 15s and 24h. See
  @doc[11fc4557732f4570] for HLL vs exact mode, caps and persistence
  semantics.
  Code: `helios/collectors/unique_trader_collector.py`
  (`UniqueTraderCollector.add_pool`, `._on_log`)
- **Logs per pool: volume.** `logsSubscribe` with `mentions=[pool_id]`;
  parses swap instructions and logs, computes USD volumes and aggregates
  15s/24h windows.
  Code: `helios/collectors/volume_collector.py` (`VolumeCollector.add_pool`,
  `._on_log_received`)

`WsClient` implements the `programSubscribe` and `logsSubscribe` wrappers;
both support `commitment` and `mentions`/`filters`.
Code: `helios/providers/ws_client.py` (`WsClient.subscribe_program`,
`WsClient.subscribe_logs`)

## HTTP JSON-RPC (poll)

- **Pool state and vault balances (snapshotter, every 15s).**
  `getMultipleAccounts([pool_state, base_vault, quote_vault], encoding=base64, commitment=finalized)`;
  decodes reserves and computes price and TVL.
  Code: `helios/collectors/pool_snapshotter.py` (`PoolSnapshotter.tick`,
  `PoolSnapshotter.tick_with_prefetched`)
- **Vault addresses from pool state (context build).**
  `getAccountInfo(pool_id, encoding=base64)`, then parses the pool state for
  the vaults.
  Code: `helios/orchestrator/pipeline/stages/snapshot_stage.py`
  (`SnapshotStage._build_pool_contexts`)
- **Mint decimals backfill (jsonParsed).**
  `getMultipleAccounts(mints, encoding=jsonParsed)`; extracts
  `parsed.info.decimals` and caches it. Before building contexts,
  `DecimalsStage` fetches missing mint decimals with batched
  `getMultipleAccounts(..., encoding=jsonParsed)`.
  Code: `helios/orchestrator/state/decimals_cache.py`
  (`DecimalsCache.fill_missing`, `DecimalsCache._fetch_batch`)
- **Transaction fetch for traders and volume.**
  `getTransaction(signature, encoding=jsonParsed, commitment=finalized)`
  extracts the fee payer and enriches swap details.
  Code: `helios/providers/shared_get_transaction_service.py`, called from
  `UniqueTraderCollector._process_batch` and `VolumeCollector._process_batch`
- **Slot tracking and timing.** `getSlot(processed/finalized)`,
  `getRecentPerformanceSamples(1)`, `getBlockTime(slot)` (fallback
  `getBlock`).
  Code: `helios/providers/slot_tracker.py` (`SlotTracker.initialize`,
  `SlotTracker.update_sync_state`, `SlotTracker.get_slot_time`)

The HTTP client is `RpcClient`, built on `aiohttp`, with retries and
backoff.
Code: `helios/providers/rpc_client.py` (`RpcClient._rpc`)

The RPC pipeline builds a `HeliusClient` (the Helius Enhanced API client)
only for its `RpcClient` and WebSocket URL; the collectors call none of its
Enhanced API methods. Other parts of the code do, for example the scam gate
and trade recovery. Avoid assuming its availability at runtime without an
API key.
Code: `helios/providers/helius_client.py` (`HeliusClient`)

## Filters

### Program filters (Raydium)

The program IDs are constants in `helios/constants.py`
(`RAYDIUM_V4_PROGRAM_DEFAULT`, `RAYDIUM_CLMM_PROGRAM_DEFAULT`,
`RAYDIUM_CPMM_PROGRAM_DEFAULT`, and the Meteora, PumpSwap and Orca
equivalents). No env variable overrides them. The orchestrator builds the
basic-discovery program list from the per-AMM flags `ENABLE_DISCOVERY_*`
for Raydium V4, CLMM and CPMM, Meteora DAMM v2 and PumpSwap (all default
false) through `RpcPipelineOrchestrator._validate_and_append_program`.
The enhanced registry comes from `ENABLE_ENHANCED_DISCOVERY_*`: Raydium V4,
Raydium CPMM and PumpSwap default to true; Raydium CLMM and Meteora DAMM v2
default to false. When one of the five Basic flags is on, Basic discovery
subscribes over WS to that program's accounts.
Code: `helios/config.py` (`ENABLE_DISCOVERY_RAYDIUM_V4`,
`ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4`)

- Basic discovery: programSubscribe per program in the allow-list.
  Code: `helios/collectors/pool_discovery.py` (`PoolDiscoveryCollector.start`)
- Enhanced discovery: logsSubscribe with `mentions=[program_id]` per
  registered program and a per-program log content filter (for Raydium V4,
  `InitializeInstruction2`).
  Code: `helios/collectors/pool_discovery_enhanced.py`
  (`EnhancedPoolDiscoveryCollector.__init__`, `.start`)

### Quote mint allow-list (ADR‑103)

The default is `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [USDC, WSOL, USD1]`.
AppConfig reads `MONITOR_ONLY_ALLOWED_QUOTES` (default True) and
`ALLOWED_MONITOR_QUOTE_TOKENS`, parsed from a CSV env value.
Code: `helios/constants.py` (`ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT`);
`helios/config.py` (`MONITOR_ONLY_ALLOWED_QUOTES`)

`PoolFetchStage` keeps only pools where **exactly one** of `token1_address`
or `token2_address` is in `ALLOWED_MONITOR_QUOTE_TOKENS` (memecoin↔base-
currency pools), excluding memecoin↔memecoin and base↔base pairs. Reference
pools always pass this filter. Keeping
`MONITOR_ONLY_ALLOWED_QUOTES=true` (the default) with the default
`ALLOWED_MONITOR_QUOTE_TOKENS` restricts monitoring to pools with one
base-currency side (USDC/WSOL/USD1) and one non-base token.
Code: `helios/orchestrator/pipeline/stages/pool_fetch_stage.py`
(`PoolFetchStage.process`, inner `_is_eligible`)

### Log content filters

- **Unique traders** require `ray_log` entries, consider swap log types
  only, and exclude system addresses if configured. Programs in
  `VAULT_DELTA_UNIQUE_TRADER_PROGRAMS` qualify by vault balance deltas.
  Code: `helios/collectors/unique_trader_collector.py`
  (`UniqueTraderCollector._should_queue_notification`, `._is_supported_swap`)
- **Enhanced discovery** looks for "initialize2: InitializeInstruction2" in
  program logs to detect the Raydium V4 pool creation transaction.
  Code: `helios/collectors/pool_discovery_enhanced.py`
  (`EnhancedPoolDiscoveryCollector.__init__`)
- **Volume** qualifies likely swaps by instruction and log parsing, and may
  align to on-chain time if enabled.
  Code: `helios/collectors/volume_collector.py`
  (`VolumeCollector._queue_potential_swap`), and calculators in
  `volume_calculator.py`

### DB-backed filters and enrichment

Decimals come from the DB (`tokens.decimals`) first, with an on-chain
`jsonParsed` fallback for missing mints.
Code: `helios/orchestrator/pipeline/stages/decimals_stage.py`
(`DecimalsStage`), `helios/orchestrator/state/decimals_cache.py`
(`DecimalsCache.fill_missing`)

### Age gating

Age gating is not a discovery filter. It is the step after discovery that
decides whether a newly discovered pool becomes ACTIVE for monitoring.

- **When.** Right after enhanced discovery parses Initialize2 and inserts
  the pool as INACTIVE; a background verifier decides on activation.
- **What it checks.** The earliest supply issuance, via Helius
  `getTransactionsForAddress` (ascending, with `paginationToken`), scanning
  `mintTo`/`mintToChecked` in top-level and inner instructions. See the
  Helius `getTransactionsForAddress` provider documentation.
- **Classifications.** `FRESH`, `OLD`, `UNKNOWN`, `FRESH_UNVERIFIED`,
  `SUSPICIOUS`. Only non-OLD and non-SUSPICIOUS pools may be activated; the
  transient classes retry after a TTL.
- **Config keys** (see `.env`/config.py):
  - `TOKEN_AGE_THRESHOLD_DAYS`, `MAX_TOKEN_AGE_FETCH_PAGES`,
    `TOKEN_AGE_MAX_CONCURRENT_REQUESTS`
  - `TOKEN_AGE_EXPECTED_MINT_POSITION`, `TOKEN_AGE_SUSPICIOUS_MINT_POSITION`
  - `TOKEN_AGE_TTL_FRESH_SECONDS`, `TOKEN_AGE_TTL_UNKNOWN_SECONDS`,
    `TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS`
  - `TOKEN_AGE_GATING_ENABLED` (kill switch; observe-only when false)
- **Metrics:**
  - `helios_token_age_classification_total{classification}`
  - `helios_token_age_pool_decisions_total{decision}` (and "would_*" in
    observe-only mode)
  - `helios_token_age_verification_seconds`
  - `helios_token_age_cap_hits_total`
  - `helios_token_age_blocktime_source_total{source}`
- **Code:** verifier helios/collectors/token_age_verifier.py; integration
  helios/collectors/pool_discovery_enhanced.py; metrics
  helios/monitoring/metrics_token_age.py

## How a cycle uses them

- **Startup.** The orchestrator wires the clients and collectors, starts
  the WS connection and schedule, then runs 15-s cycles.
  Code: `helios/orchestrator/rpc_pipeline_orchestrator.py`
  (`RpcPipelineOrchestrator.__init__`, `.start`, `.run`)
- **Discovery.** Basic discovery (WS programSubscribe) enqueues pool
  candidates on account updates for allowed programs. Enhanced discovery
  (WS logsSubscribe and the Initialize2 filter) enqueues tx signatures for
  validation, with optional auto-insert to `pools`.
  Code: `helios/collectors/pool_discovery.py` (`PoolDiscoveryCollector.start`);
  `helios/collectors/pool_discovery_enhanced.py`
  (`EnhancedPoolDiscoveryCollector.start`, `._on_log`, `._enqueue`)
- **Per-pool subscriptions.** TxCounter (WS) produces `tx_count_15s`;
  UniqueTraderCollector (WS + HTTP getTransaction) produces
  `unique_traders_15s/24h`; VolumeCollector (WS + HTTP getTransaction +
  price oracle) produces `volume_15s_usd`, `volume_24h_usd` and
  `buy/sell_volume_15s_usd`.
- **Snapshotting (polling).** Every 15s the orchestrator prefetches and/or
  calls `getMultipleAccounts` to read the pool state and vaults, computes
  prices and TVL, merges the per-pool WS aggregates and persists to the DB.
  Code: `helios/collectors/pool_snapshotter.py` (`PoolSnapshotter.tick`);
  merge points in `helios/orchestrator/pipeline/stages/persistence_stage.py`
  (`PersistenceStage.process`)

## Fifteen-second snapshot windows

The 15-second snapshot combines streaming inputs with HTTP polling. The
window boundaries are enforced as follows.

- **Scheduling and boundary alignment.** The orchestrator aligns cycles to
  the next 15-second boundary, defined by
  `HeliusRPC.PIPELINE_INTERVAL_SECONDS`, via `seconds_until_next_boundary(...)`.
  Code: `helios/orchestrator/rpc_pipeline_orchestrator.py`
  (`RpcPipelineOrchestrator.run`)
- **Transaction counts (strict windowing).** `TransactionCounter` rotates
  15-second buckets internally on wall-clock boundaries (same interval). On
  each rotation it enqueues the completed buckets; `TxDrainStage` drains
  them at the start of the cycle and aggregates per-pool `tx_count_15s`.
  Code: rotation: `helios/collectors/tx_counter.py`
  (`TransactionCounter._rotate_buckets`); drain:
  `helios/orchestrator/pipeline/stages/tx_drain_stage.py` (`TxDrainStage`)
- **Unique traders and volume (windows anchored to tx timestamps).** Both
  collectors keep a `current_15s_window` whose start is aligned to the
  nearest 15-second boundary from each transaction's (block) timestamp. A
  window rotates when a transaction in a new window arrives.
  - Unique traders: `_update_15s(...)` aligns with `_align_to_15s` and
    aggregates fee payers for the window; `get_trader_counts(pool_id)`
    returns the counts on demand, and they are attached to snapshots.
    Code: align/rotate: `helios/collectors/unique_trader_collector.py`
    (`UniqueTraderCollector._update_15s`, `._align_to_15s`); read counts:
    `UniqueTraderCollector.get_trader_counts`; attach:
    `PersistenceStage.process`
  - Volume: `VolumeCalculator` aligns 15-second windows via
    `_align_to_15s(current_time)`; `get_pool_volumes(...)` returns a pool's
    current 15s and 24h aggregates, which the orchestrator attaches to
    snapshots.
    Code: align/rotate: `helios/calculators/volume_calculator.py`
    (`VolumeCalculator._update_15s_window`, `._align_to_15s`); read:
    `helios/collectors/volume_collector.py` (`VolumeCollector.get_pool_volumes`);
    attach: `PersistenceStage.process`
  - Because transactions in the new window drive the rotation, the unique
    trader "current 15s" values reflect the active window at snapshot time
    (typically just after the boundary). `tx_count_15s` reflects the fully
    closed previous window, because of the counter's rotation loop.
  - The 15 s volume is checked against the cycle's window. `PersistenceStage`
    anchors `ctx.slot_time` to its 15-second window, as `MLGridStage` does,
    and writes the calculator's 15 s volume only when the calculator's
    current window starts there. Otherwise it writes zero 15 s volume and
    keeps the counter's `tx_count_15s`. An idle pool, a pool whose swaps are
    unpriced (a WSOL leg during a SOL/USD outage) and a busy pool whose
    calculator has already rotated into the next window all get zero.
    `slot_time` is the block time of the finalized slot, which trails the
    cycle start by the finalization lag, so the cycle's window is normally
    the one that has just closed.
  - This hybrid design is acceptable for operational monitoring; keep it in
    mind when reading near-boundary snapshots.
- **Merge and persist.** After the WS data is attached, snapshots include
  the state (vault reserves, price, tvl), `tx_count_15s`,
  `volume_15s_usd`/`buy`/`sell`, `unique_traders_15s` and 24h rollups where
  applicable. They are written in a single batch to `pool_timeseries`. When
  the calculator's window is the cycle's window and both `tx_counter` and
  `VolumeCollector` provide a count, `PersistenceStage` uses `max(...)` to
  avoid a lower count.
  Code: `helios/orchestrator/pipeline/stages/persistence_stage.py`
  (`PersistenceStage.process`)
- **Optional alignment refinement.** The volume window anchor can align to
  on-chain `blockTime` (`VOLUME_ALIGN_TO_BLOCKTIME=true`) to reduce drift
  against the unique trader windows.
  Code: `helios/collectors/volume_collector.py` (`VolumeCollector`,
  `VOLUME_ALIGN_TO_BLOCKTIME`)

## Pitfalls

- **No per-pool Prometheus labels.** Keep per-pool aggregates in the DB and
  export only overall aggregates to Prometheus (as per spec).
- **Reconnects.** WS disconnects auto-resubscribe; make sure `WsClient`
  tracks the desired subscriptions so they survive reconnects.
  Code: `helios/providers/ws_client.py` (`WsClient._run_reconnect_loop`)
- **Unique trader spikes.** Check the WS logs for `ray_log` frequency and
  fetch the transactions for fee payer analysis (the UniqueTraderCollector
  path).
