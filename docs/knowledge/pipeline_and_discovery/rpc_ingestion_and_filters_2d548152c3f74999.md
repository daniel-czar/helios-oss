---
id: 2d548152c3f74999
kind: kb
title: "RPC Data Ingestion Modes (WebSocket vs HTTP) and Filters"
created: 2025-11-17
updated: 2026-11-28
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
  Raydium program ID; emits DiscoveredPool candidates.
  Code: helios/collectors/pool_discovery.py:67
- **Program logs: Raydium Initialize2 detection (enhanced discovery).**
  `logsSubscribe` with `mentions=[RAYDIUM_V4_PROGRAM]`; looks for
  "initialize2: InitializeInstruction2" in the log text and enqueues the
  signatures for validation.
  Code: helios/collectors/pool_discovery_enhanced.py:63, helios/collectors/pool_discovery_enhanced.py:95
- **Logs per pool: transaction counting.** `logsSubscribe` with
  `mentions=[pool_id]`; aggregates tx counts per 15s window.
  Code: helios/collectors/tx_counter.py:82–83
- **Logs per pool: unique traders.** `logsSubscribe` with
  `mentions=[pool_id]`; keeps `ray_log` entries that indicate a swap,
  fetches the transaction for the fee payer, and aggregates unique traders
  per 15s and 24h. See @doc[11fc4557732f4570] for HLL vs exact mode, caps
  and persistence semantics.
  Code: helios/collectors/unique_trader_collector.py:101–118
- **Logs per pool: volume.** `logsSubscribe` with `mentions=[pool_id]`;
  parses swap instructions and logs, computes USD volumes and aggregates
  15s/24h windows.
  Code: helios/collectors/volume_collector.py:60, helios/collectors/volume_collector.py:98–110

`WsClient` implements the `programSubscribe` and `logsSubscribe` wrappers;
both support `commitment` and `mentions`/`filters`.
Code: helios/providers/ws_client.py:172–219, helios/providers/ws_client.py:220–280

## HTTP JSON-RPC (poll)

- **Pool state and vault balances (snapshotter, every 15s).**
  `getMultipleAccounts([pool_state, base_vault, quote_vault], encoding=base64, commitment=finalized)`;
  decodes reserves and computes price and TVL.
  Code: helios/collectors/pool_snapshotter.py:46–74, helios/collectors/pool_snapshotter.py:86–122
- **Vault addresses from pool state (context build).**
  `getAccountInfo(pool_id, encoding=base64)`, then parses the pool state for
  the vaults.
  Code: helios/orchestrator/rpc_pipeline_orchestrator.py:324–333
- **Mint decimals backfill (jsonParsed).**
  `getMultipleAccounts(mints, encoding=jsonParsed)`; extracts
  `parsed.info.decimals` and caches it. Before building contexts, the
  orchestrator fetches missing mint decimals with batched
  `getMultipleAccounts(..., encoding=jsonParsed)`.
  Code: helios/orchestrator/rpc_pipeline_orchestrator.py:559–617
- **Transaction fetch for traders and volume.**
  `getTransaction(signature, encoding=jsonParsed, commitment=finalized)`
  extracts the fee payer and enriches swap details.
  Code: helios/collectors/unique_trader_collector.py:126–143; helios/collectors/volume_collector.py (uses parser + tx if needed)
- **Slot tracking and timing.** `getSlot(processed/finalized)`,
  `getRecentPerformanceSamples(1)`, `getBlockTime(slot)` (fallback
  `getBlock`).
  Code: helios/providers/slot_tracker.py:33–76, helios/providers/slot_tracker.py:78–117; also cited as slot_tracker.py:51–76, 96–117

The HTTP client is `RpcClient`, built on `aiohttp`, with retries and
backoff.
Code: helios/providers/rpc_client.py:73–163, 191–238, 240–257

The Helius Enhanced API endpoints are scaffolded but not used by the RPC
collectors (kept for future optimisations such as batch parsed
transactions); avoid assuming its availability at runtime without an API
key.
Code: helios/providers/helius_client.py:109–160, 189–236

## Filters

### Program filters (Raydium)

Defaults live in `constants.py`: the Raydium program IDs
(`RAYDIUM_PROGRAM_IDS_DEFAULT`) and `RAYDIUM_V4_PROGRAM_DEFAULT`. AppConfig
parses overrides from the env: `RAYDIUM_PROGRAM_IDS_RAW` and
`RAYDIUM_V4_PROGRAM`. To monitor another Raydium program, set
`RAYDIUM_PROGRAM_IDS_RAW`; basic discovery then subscribes over WS to that
program's accounts.
Code: helios/constants.py:204–239; helios/config.py:498–544 (parsing helpers around program IDs)

- Basic discovery: programSubscribe per program in the allow-list.
  Code: helios/collectors/pool_discovery.py:67–79
- Enhanced discovery: logsSubscribe with `mentions=[RAYDIUM_V4_PROGRAM]` and
  the log content filter (`InitializeInstruction2`).
  Code: helios/collectors/pool_discovery_enhanced.py:63–67, 95–101

### Quote mint allow-list (ADR‑103)

The default is `ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [USDC, WSOL, USD1]`.
AppConfig reads `MONITOR_ONLY_ALLOWED_QUOTES` (default True) and
`ALLOWED_MONITOR_QUOTE_TOKENS`, parsed from a CSV env value.
Code: helios/constants.py:240–260; helios/config.py:410–433

`PoolFetchStage` keeps only pools where **exactly one** of `token1_address`
or `token2_address` is in `ALLOWED_MONITOR_QUOTE_TOKENS` (memecoin↔base-
currency pools), excluding memecoin↔memecoin and base↔base pairs. Keeping
`MONITOR_ONLY_ALLOWED_QUOTES=true` (the default) with the default
`ALLOWED_MONITOR_QUOTE_TOKENS` restricts monitoring to pools with one
base-currency side (USDC/WSOL/USD1) and one non-base token.
Code: helios/orchestrator/pipeline/stages/pool_fetch_stage.py; also cited as helios/orchestrator/rpc_pipeline_orchestrator.py:287–295

### Log content filters

- **Unique traders** require `ray_log` entries, consider swap log types
  only, and exclude system addresses if configured.
  Code: helios/collectors/unique_trader_collector.py:112–118, 158–177
- **Enhanced discovery** looks for "initialize2: InitializeInstruction2" in
  program logs to detect the pool creation transaction.
  Code: helios/collectors/pool_discovery_enhanced.py:95–101
- **Volume** qualifies likely swaps by instruction and log parsing, and may
  align to on-chain time if enabled.
  Code: helios/collectors/volume_collector.py:1–110 (subscribe/enqueue), and calculators in `volume_calculator.py`

### DB-backed filters and enrichment

Decimals come from the DB (`tokens.decimals`) first, with an on-chain
`jsonParsed` fallback for missing mints.
Code: helios/orchestrator/rpc_pipeline_orchestrator.py:536–557, 559–617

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
  Code: helios/orchestrator/rpc_pipeline_orchestrator.py:104–174 (wiring at 120, 141–174)
- **Discovery.** Basic discovery (WS programSubscribe) enqueues pool
  candidates on account updates for allowed programs. Enhanced discovery
  (WS logsSubscribe and the Initialize2 filter) enqueues tx signatures for
  validation, with optional auto-insert to `pools`.
  Code: helios/collectors/pool_discovery.py:67–79; helios/collectors/pool_discovery_enhanced.py:63–101, 178–199
- **Per-pool subscriptions.** TxCounter (WS) produces `tx_count_15s`;
  UniqueTraderCollector (WS + HTTP getTransaction) produces
  `unique_traders_15s/24h`; VolumeCollector (WS + HTTP getTransaction +
  price oracle) produces `volume_15s_usd`, `volume_24h_usd` and
  `buy/sell_volume_15s_usd`.
- **Snapshotting (polling).** Every 15s the orchestrator prefetches and/or
  calls `getMultipleAccounts` to read the pool state and vaults, computes
  prices and TVL, merges the per-pool WS aggregates and persists to the DB.
  Code: helios/collectors/pool_snapshotter.py:86–122; merge points at helios/orchestrator/rpc_pipeline_orchestrator.py:426–445

## Fifteen-second snapshot windows

The 15-second snapshot combines streaming inputs with HTTP polling. The
window boundaries are enforced as follows.

- **Scheduling and boundary alignment.** The orchestrator aligns cycles to
  the next 15-second boundary, defined by
  `HeliusRPC.PIPELINE_INTERVAL_SECONDS`, via `_sleep_until_boundary(...)`.
  Code: helios/orchestrator/rpc_pipeline_orchestrator.py:649–656; cycle usage at helios/orchestrator/rpc_pipeline_orchestrator.py:183, 202
- **Transaction counts (strict windowing).** `TransactionCounter` rotates
  15-second buckets internally on wall-clock boundaries (same interval). On
  each rotation it enqueues the completed buckets; the orchestrator drains
  them at the start of the cycle and aggregates per-pool `tx_count_15s`.
  Code: rotation: helios/collectors/tx_counter.py:121–145; drain: helios/orchestrator/rpc_pipeline_orchestrator.py:246–264; attach: 421–423
- **Unique traders and volume (windows anchored to tx timestamps).** Both
  collectors keep a `current_15s_window` whose start is aligned to the
  nearest 15-second boundary from each transaction's (block) timestamp. A
  window rotates when a transaction in a new window arrives.
  - Unique traders: `_update_15s(...)` aligns with `_align_to_15s` and
    aggregates fee payers for the window; `get_trader_counts(pool_id)`
    returns the counts on demand, and they are attached to snapshots.
    Code: align/rotate: helios/collectors/unique_trader_collector.py:178–205; read counts: 328–334; attach: helios/orchestrator/rpc_pipeline_orchestrator.py:439–445
  - Volume: `VolumeCalculator` aligns 15-second windows via
    `_align_to_15s(current_time)`; `get_pool_volumes(...)` returns a pool's
    current 15s and 24h aggregates, which the orchestrator attaches to
    snapshots.
    Code: align/rotate: helios/calculators/volume_calculator.py:24–56 (also cited as calculators/volume_calculator.py:14–56); read: helios/collectors/volume_collector.py:508–517; attach: helios/orchestrator/rpc_pipeline_orchestrator.py:426–438
  - Because swaps or transactions in the new window drive the rotation for
    these two, their "current 15s" values reflect the active window at
    snapshot time (typically just after the boundary). `tx_count_15s`
    always reflects the fully closed previous window, because of the
    counter's rotation loop. This hybrid design is acceptable for
    operational monitoring; keep it in mind when reading near-boundary
    snapshots.
- **Merge and persist.** After the WS data is attached, snapshots include
  the state (vault reserves, price, tvl), `tx_count_15s`,
  `volume_15s_usd`/`buy`/`sell`, `unique_traders_15s` and 24h rollups where
  applicable. They are written in a single batch to `pool_timeseries`. When
  both `tx_counter` and `VolumeCollector` provide a count, the
  orchestrator uses `max(...)` to avoid a lower count (435–436).
  Code: attach volume/traders: helios/orchestrator/rpc_pipeline_orchestrator.py:426–445; persist: 447–459
- **Optional alignment refinement.** The volume window anchor can align to
  on-chain `blockTime` (`VOLUME_ALIGN_TO_BLOCKTIME=true`) to reduce drift
  against the unique trader windows.
  Code: helios/collectors/volume_collector.py:33–47

## Pitfalls

- **No per-pool Prometheus labels.** Keep per-pool aggregates in the DB and
  export only overall aggregates to Prometheus (as per spec).
- **Reconnects.** WS disconnects auto-resubscribe; make sure `WsClient`
  tracks the desired subscriptions so they survive reconnects.
  Code: helios/providers/ws_client.py:262–279
- **Unique trader spikes.** Check the WS logs for `ray_log` frequency and
  fetch the transactions for fee payer analysis (the UniqueTraderCollector
  path).
