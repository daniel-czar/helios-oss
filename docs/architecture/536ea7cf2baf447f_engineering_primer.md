---
id: 536ea7cf2baf447f
alias: "fat inside video firm violin display"
kind: knowledge
title: "Engineering Primer: Project Helios"
created: 2025-11-19
updated: 2026-12-01
summary: "Working mental model of Helios for engineers who read or change the code: the problem, the runtime flows, the contracts and invariants each service must respect."
---

# Engineering primer: Project Helios

This primer gives engineers a working mental model of Helios: the problem it
was built for, the runtime flows to keep in your head, and the contracts and
invariants to respect when you change code. The
[architecture overview](da3349d4a7994708_architecture_overview.md) describes
what the system is and where each part lives, including its reference
configuration; for implementation detail, follow its links to the knowledge
base and runbooks.

## The problem and the thesis

Helios looks for the few newly created Solana liquidity pools that grow
sharply. The environment is hard:

- **Noisy.** A large fraction of new pools are scams or low-quality assets.
- **Risky.** Short-term volatility is intense, and liquidity can vanish.
- **Competitive.** Specialised bots snipe T+0 opportunities.

The system was built on two working hypotheses:

- **Edge comes from proprietary data:** high-resolution, structured time
  series that most competitors do not have.
- **ML works best after the initial chaos.** Helios therefore focuses on a
  post-chaos window that starts around **T+15 minutes** after pool creation,
  not on the first seconds.

How the hypotheses held up is in the README's
[Research result](../../README.md#research-result).

The technical approach rests on three pillars:

1. **Proprietary data.** The data pipeline collects 15-second time series
   from pool inception, aligned with the oracle's, the labeller's and the
   trading service's view of the world. It is optimised for the precision
   and provenance of on-chain data: decoders, windowed metrics and labels.
2. **A strict decision contract.** `decision_funnel_v1` is the intended
   production scaffold behind the existing prediction facade; it runs only
   with `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1`, and the default is
   `legacy_prediction_set`. Exact singleton `[1]` remains the live buy
   signal for any future activation.
3. **Crash-safe execution.** Database-backed two-phase reservation of
   capital, a three-phase transaction pattern that keeps DB locks short,
   mark-then-execute exits, a scam-gate predicate layer (ADR-165) and
   multi-level RPC failover (ADR-168).

## How the system hangs together

1. The **data pipeline** (the Helius RPC pipeline) discovers pools, decodes
   on-chain state, maintains time series and labels, and produces a
   venue-aligned SOL/USD price through a five-pool, multi-protocol oracle.
2. The **prediction service** reads from Postgres, builds features and
   writes BUY/EXIT predictions to `predictions_outbox`.
3. The **trading service** consumes predictions, runs safety and risk checks,
   executes trades and manages positions and bankroll.

Postgres is both the canonical store and the message bus. Knowing the key
tables (`pools`, `pool_timeseries`, `predictions_outbox`, `open_positions`,
`executed_trades`, `trading_bankroll`, `capital_reservations`, `pool_labels`)
matters more than the details of any single module.

Keep these runtime rules in mind while you read the code:

- Trading buys only on exact singleton **`[1]`** and rejects malformed,
  ambiguous, missing or stale signals.
- Durable `[0]` funnel outputs are audit-only by default; retryable
  no-decision state uses `prediction_funnel_attempts`.
- Route-specific exit metadata may be propagated only after validation. The
  final route-exit values remain product and R&D activation inputs.
- Scam-gate evidence writing is **independent of `SCAM_GATE_ENABLED`**. With
  serving off, `pool_labels` still accumulates audit data through
  `helios/scam_gate/observability.py`. Flipping the wrong toggle is a real
  failure mode: read ADR-165 before you change either.

Whenever you change code, ask:

- Which tables and invariants are involved?
- Which service owns the write?
- How do other services see or consume the result?

## Data pipeline

### RPC pipeline

The primary pipeline runs from `helios.orchestrator.rpc_pipeline_orchestrator`
(`PIPELINE_PROVIDER=helius`). `CyclePipeline` drives 15-second,
wall-clock-aligned cycles. The pipeline uses:

- **WebSocket subscriptions to Helius** for pool creation events (e.g.
  Raydium Initialize2 and other AMM programs) and per-pool swap logs
  (ray_log, etc.);
- **HTTP RPC** for full transaction bodies (`getTransaction(jsonParsed)`) and
  on-chain account state (`getMultipleAccounts(jsonParsed)`), including mint
  metadata and decimals.

As a mental model, a cycle moves through these stages. The exact execution
order, which also includes `SideCollectorSyncStage` and `MLGridStage`, is in
`_build_pipeline` in `helios/orchestrator/rpc_pipeline_orchestrator.py`.

| Stage | What it does |
| :-- | :-- |
| `Discovery` | detect new pools and mints |
| `SyncState` | make sure the latest slot and block time are known |
| `TxDrain` | fetch relevant transactions |
| `PoolFetch` | load account state and snapshots |
| `Filter` | discard unsupported or invalid pools |
| `Decimals` | resolve token decimals, with a DB-first cache |
| `Snapshot` | build per-pool metric snapshots (TVL, volume, unique traders) |
| `Persistence` | write time series and windows to Postgres through a source-aware DAL (`WriteContext(source=RPC_LIVE)`) |
| `Oracle` | update the in-memory SOL/USD canary via `MultiPoolOracleStage` |
| `Ops` | heartbeats, metrics and optional Telegram notifications |

**Decoders.** A program-ID registry routes pools to AMM/CLMM decoders.
Layouts are centralised (no magic offsets) and Token/Token-2022-aware. A
TTL-based probe cache (`DECODER_PROBE_TTL_SECONDS`) avoids repeated failed
decodes. Decoding is strict decode-or-skip: corrupt data never reaches
Postgres.

**Sampling** explains "skipped" snapshots. All quote-allowed pools stay
WebSocket-subscribed, but only a subset is snapshotted over HTTP RPC each
cycle: ACTIVE pools every cycle, EARLY pools every N cycles, LATE pools every
M cycles. `ENABLE_PER_STATUS_SAMPLING`, `SAMPLE_EARLY_EVERY_N`,
`SAMPLE_LATE_EVERY_M` and a persisted cycle index
(`ENABLE_CYCLE_INDEX_PERSISTENCE`) control it.

### SOL/USD oracle

A committee of five pools, all marked `is_reference_pool=true` in `pools`:
four SOL/USDC pools (Raydium V4, Raydium CLMM, Meteora DAMM v2, Orca
Whirlpool) and one WSOL/USD1 pool (Raydium CLMM). The committee is defined
in `ORACLE_COMMITTEE_POOL_EXPECTATIONS` in
`helios/pricing/sol_usd_committee.py`.

`MultiPoolOracleStage` computes a price per pool from reserves, aggregates
them by median with outlier rejection, and emits a SOL/USD price with a
confidence level. A background loop persists it to `pipeline_state`
(`sol_usd_oracle_price|timestamp|confidence|pools_used`), and Prometheus
metrics expose price, confidence and pool participation.

Live trading and pricing logic should treat this oracle as the single source
of truth for SOL/USD. The only external SOL/USD source is offline: the
Bitquery ingest that fills `sol_usd_historical` for backfill.

### Labeller and reaper

- **Pool labeller** (`helios/labeller/` and `helios/workers/pool_labeller.py`)
  runs O(1) heuristics on new pools: same-block coordination, supply drain,
  supply outside pool, high initial liquidity. It writes labels to
  `pool_labels` with provenance. Each heuristic declares which programs it
  applies to; some checks are meaningless for Pump.fun, for example.
- **Reaper** (`helios/workers/reaper.py`) periodically inactivates pools that
  meet a conservative AND rule: matured beyond a grace period, not a
  reference pool, no open positions, enough liquidity samples, and median and
  last K samples below a configured USD threshold. It records decisions on
  `pools` (`manual_inactive`, `reaped_at`, `reaped_reason`, `reaped_meta`).
  Dry-run mode logs candidates and leaves `pools` unchanged.

Treat the two as a pair: labels provide context, the reaper makes decisions.
A schema change in one usually needs thought in the other.

### Legacy Solscan pipeline

`helios.continuous_runner` (`PIPELINE_PROVIDER=solscan`) ran pull-based
discovery and collection against Solscan Pro. It produced the initial dataset
and model training. In Dec 2025 the default pipeline provider changed from
`solscan` to `helius`. The runner is no longer in the code, and
`helios.orchestrator.rpc_main` exits unless `PIPELINE_PROVIDER=helius`.
Compatibility traces remain, such as `DataSource.LEGACY_SOLSCAN` and queries
on `collection_method='solscan'` rows.

## Prediction service

The entry point is `helios.prediction.main`. It always runs the frontier
worker; it runs the exit worker only when `ENABLE_EXIT_MODEL_PREDICTIONS` is
true (default false).

- The **frontier worker** finds pools at T+15 minutes with enough data,
  builds features from the `*_timeseries` tables, and writes BUY signals to
  `predictions_outbox`.
- The **exit worker** finds predictions that reach T+30 minutes, produces
  exit targets and archetypes, and updates the same row.

Models are stored and versioned in the `model_registry` table and loaded by
`ModelLoader` with SHA-256 checksum verification. The default
`legacy_prediction_set` family loads the superseded XGB-040 bundle
(`frontier_model_xgb_buy_v1`). The `decision_funnel_v1` scaffold validates
a promoted manifest, model artifacts and sidecar packages before startup
activation.
Active funnel outcomes still collapse to the existing storage-facing
contract: `[1]` claimable buy, `[0]` audit-only no-buy, or a retryable
no-terminal state.

Rules of thumb:

- A change to a feature definition must land in training and in the live
  `PredictionEngine`.
- Introduce a new model version through promoted manifest, model and sidecar
  artifacts, registry entries and config flags, never through hardcoded IDs.
- Treat FAISS-specific frontier assumptions in older docs or code comments as
  historical, unless the active bundle explicitly requires
  `winner_neighbor_ratio`.

## Trading service

The entry point is `helios.trading.main`. Its core loops are:

- `TradingWorker` consumes predictions and executes trades with the
  three-phase transaction pattern.
- `PositionEnrichmentTask` is an optional legacy path that attaches exit
  targets to open positions once the exit model has produced them.
- `PriceMonitorTask` runs the mark-then-execute exit loop.

### Execution

`TradeExecutor` (the modular executor package, aliasing the old
`JupiterExecutor`) orchestrates quote fetching (direct or Jupiter),
instruction construction, and submission (standard RPC, or Jito/Helius
Sender).

- Direct swaps (`SWAP_PROVIDER=direct`) use the on-chain AMM builders in
  `helios/trading/direct_swap/`.
- Jupiter swaps (`SWAP_PROVIDER=jupiter`) request a pre-built transaction
  from Jupiter.
- Jito/Helius Sender (`helios/trading/jito/`) adds optional MEV protection,
  with an adaptive tip strategy.
- PumpSwap pools support a cashback claim path with fail-closed cashback
  account reads (ADR-167).

### Bankroll and inventory

`trading_bankroll` holds the USD bankroll. `capital_reservations` implements
the two-phase reservation protocol:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> PENDING: reserve
    PENDING --> COMMITTED: trade succeeds
    PENDING --> ROLLED_BACK: trade fails
```

`trading_inventory_log` tracks SOL/USDC balances and NAV over time.
`ENABLE_SOL_INPUT` turns on SOL-denominated trading for SOL-quoted pools
while risk and PnL stay in USD.

### Token safety

`TokenSafetyChecker` runs the pre-trade token checks. It reads mint account
fields (freeze authority, mint authority, Token-2022 extensions) and blocks
when the mint account cannot be read (`mint_info_unavailable`). Its
empirical honeypot check reads `swap_transactions`, which the pipeline fills
only with `PERSIST_INDIVIDUAL_SWAPS=true` (default false). These in-house
checks replace the earlier external providers (TokenSniffer, RugCheck).
`SECURITY_CHECK_ENABLED` (default true) is the master switch.

### Live decision contract

`DecisionAndRiskEngine.should_buy` enforces the full live gate:

- the prediction set must equal `{1}`;
- ambiguous `[0, 1]` is rejected;
- `entry_liquidity_usd` must be present and at least `5000`;
- current liquidity, freshness, bankroll and security checks still apply;
- the scam-gate predicate layer runs here when `SCAM_GATE_ENABLED=true`;
  with serving off, the predicates only emit evidence (ADR-165).

`OpenPositionRegistry` seeds new positions with `target_multiple=4.0` and
`max_hold_hours=6` in the direct S1 path. `PriceMonitorTask` exits when the
target or the timeout is reached. Stop-loss is an explicit operator overlay
outside the canonical default posture.

### Scam-gate layer

The scam gate lives in `helios/scam_gate/`:

- `predicates.py` exports `scam_gate_predicates_v1` with four labels:
  `scam:blacklisted_creator`, `scam:supply_outside_pool`,
  `scam:same_slot_whale`, `scam:same_slot_coordinated`.
- `blacklist_builder.py`, `pool_creator_resolver.py` and `cex_wallets.py`
  form the offline operator path that produces the active blacklist version.
- `observability.py` writes evidence whether or not serving is on;
  `console_monitor.py` is the live operator stream.

Its settings are listed in the overview's
[configuration section](da3349d4a7994708_architecture_overview.md#scam-gate-adr-165).

When you work on trading, always reason about two things:

- what happens if a process dies **between** the DB write and the on-chain
  send, or the other way round;
- whether a new code path respects the reservation protocol and the
  inventory invariants.

## From research to runtime

`dev/ml_lab/` is the offline research, training and evaluation peer of the
runtime services. Runtime never imports from it. Its frozen artifacts,
registry entries, metadata sidecars, replay contracts, package evidence and
model bundles are how runtime promotion candidates become auditable.

The path from research to runtime is:

1. train and evaluate in ML Lab;
2. freeze a model bundle;
3. register it in `model_registry`, checksummed;
4. the runtime loads it through `ModelLoader`.

Replay contracts re-execute a frozen artifact against new data without
re-training; they are the canonical safe-evaluation seam.

Start with `dev/ml_lab/scripts/` for the CLI seams and `dev/ml_lab/lib/` for
the library; `dev/ml_lab/CONTEXT.md` and `dev/ml_lab/README.md` hold the
operating rules. The overview's
[ML Lab section](da3349d4a7994708_architecture_overview.md#ml-lab-research-plane)
lists every component, and
[ML Lab Research Control Plane](../knowledge/research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md)
is the current reference.

## What the system must provide

- **Reproducible signals.** Feature construction is deterministic and
  reproducible from DB contents. Models are versioned and checksummed, and
  loading is deterministic. `decision_funnel_v1` terminal decisions collapse
  to the existing prediction-set boundary, with exact singleton `[1]` as the
  live buy signal for any future activation. Raw probabilities and per-stage
  traces are observability and audit material, never hidden trading
  overlays.
- **Resilient execution.** Trading runs several workers concurrently via
  `SKIP LOCKED`. Circuit breakers wrap external APIs to stop cascading
  failures. Kill switches and configuration flags guard the critical failure
  modes, such as an RPC outage or oracle problems.
- **Observability.** Every major component exposes Prometheus metrics: the
  RPC pipeline (WS state, RPC latencies, cycle durations, snapshot
  success/skip/error counts), prediction (frontier and exit counts, error
  counts by type, and one latency histogram whose samples all carry
  `kind="frontier"`) and trading (decision counts, execution outcomes, Jito
  path usage, error breakdown). Control signals such as reaper candidates,
  labeller labels and oracle confidence show in logs and metrics. `helios-dashboard`
  gives the quick view and Grafana the deep one; the overview's
  [Observability section](da3349d4a7994708_architecture_overview.md#observability)
  has the details.
- **Type-safe, config-driven design.** `AppConfig` is the single source of
  truth for configuration. Parse and validate external inputs early
  (Pydantic models, TypedDicts). Feature flags and environment variables
  drive runtime behaviour, not hardcoded branching.

## Design decisions and what they mean for your change

| Decision | What it means when you change code |
| :-- | :-- |
| Postgres as message bus | A new cross-service integration usually adds or extends a table, wired through DAL classes, instead of a message queue. |
| Prediction outbox as decision contract | Changing live strategy often means changing what is written to or enforced from `predictions_outbox` (`buy_prediction_set`, `entry_liquidity_usd`, optional `exit_bucket`), not only model code. |
| Staged RPC pipeline | New pipeline behaviour usually belongs in a dedicated stage or state manager, not in ad-hoc logic in one monolithic loop. |
| Five-pool multi-protocol oracle | New pricing logic should respect the oracle as the SOL/USD source of truth; avoid inline vendor calls in business logic. |
| Direct AMM builders and Jupiter | Single-pool swaps should trend toward the direct path; Jupiter stays for multi-hop routing. A new AMM usually needs a decoder and a direct swap builder, wired into the registry. |
| Two-phase reservation, mark-then-execute | Any new trading flow (partial exits, stop-loss variants) must integrate with reservations and avoid long-running transactions. |
| In-house security first | `TokenSafetyChecker` is the only pre-trade token check. Build new security logic on the in-house primitives. |
| Labeller plus reaper | A new pool-risk heuristic usually means a new label type and updated kill principles, not inline "if suspicious: skip" logic. |

## Before you start a change

1. **Which service boundary am I crossing, if any?** If you are editing both
   trading and prediction, consider whether a new table, column or DAL
   method is the right abstraction.
2. **Which invariants am I touching?** Bankroll (no double-spend), oracle (no
   inline vendor pricing in trading paths), time series (monotonic
   timestamps; 15-second cadence semantics).
3. **How will it show up in operation?** Are there metrics, logs or alerts
   for the new behaviour? Is there a feature flag to turn it off quickly?
4. **Where do the tests go?** Usually a unit test next to the module, plus a
   small integration test across the key boundary (DAL → DB, pipeline stage
   → DB, trading worker → DB).

## Where to start

Read first:

- [Architecture Overview](da3349d4a7994708_architecture_overview.md); this
  primer assumes you have at least skimmed it.
- [Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md):
  scaffold versus activation truth.
- [XGB Decision Layer S1](../knowledge/prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md),
  [XGB Buy Runtime Decision](../knowledge/prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md)
  and [XGB Sell-Side Posture](../knowledge/trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md):
  the superseded XGB lineage for buy runtime semantics and sell posture.
- [Render Tiny-Live Deployment Plan](../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md):
  deployment lineage; it needs decision-funnel activation proof before it
  can serve as live activation guidance.
- [Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md):
  the local visual workflow for ML Lab run artifacts. The Observatory lives
  under `deploy/observability/observatory/`, which this distribution does not
  include; it starts from the repository root with
  `.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710`
  at `http://127.0.0.1:8710/`.
- The multi-currency and direct-swap specs and knowledge pages for trading
  behaviour.

Then trace one path end to end in the code:

- pool creation → time series → frontier prediction → trading decision →
  open position; or
- a position's creation → monitoring → exit → final P&L.

Once those flows feel familiar, most new features fit one of three places:
new fields or derived metrics in the pipeline; new model versions or features
in prediction; new execution paths, risk checks or accounting details in
trading.

For schema-level and configuration detail, the overview and the code
(`helios/config.py`, the DAL modules and the workers) are the final source of
truth.
