---
id: 536ea7cf2baf447f
alias: "fat inside video firm violin display"
kind: primer
title: "Engineering Primer: Project Helios"
created: 2025-11-19
updated: 2026-05-11
---

# Engineering Primer: Project Helios

This primer is a companion to the architecture overview. It is written for engineers who want a *mental model* of how Helios works in practice and how to navigate and extend the codebase.

Where the architecture overview focuses on *what* the system is, this primer focuses on:

- The **problem** Helios is designed to solve.
- The **high‑level approach** and constraints.
- The **core runtime flows** a developer should have in their head.
- The **patterns and contracts** you must respect when changing code.

For implementation‑level details, see [Architecture Overview](./da3349d4a7994708_architecture_overview.md) and the referenced knowledge/runbook documents.

One operator-facing orientation note up front: Helios now has two runtime observability web surfaces by design. Start with `helios-dashboard` for a fast, glanceable phone/browser view of service and runtime health; keep Grafana for deeper investigation, history, and alert-oriented analysis. For ML lab research artifacts, use the local Model Observatory under `deploy/observability/observatory/`.

---

## 1. Problem and Strategy

### 1.1 Problem Definition

Helios targets high‑growth “moonshot” opportunities among newly created liquidity pools on Solana. The challenge is to operate in an environment characterized by:

- High noise: a large fraction of new pools are scams or low‑quality assets.
- High risk: intense short‑term volatility; liquidity can vanish.
- High competition: specialized bots aggressively snipe T+0 opportunities.

The core thesis:

- **Alpha comes from proprietary data** — high‑resolution, structured time‑series that most competitors do not have.
- **ML works best after the initial chaos** — Helios focuses on a **post‑chaos window** starting around **T+15 minutes** after pool creation, not the first seconds.

### 1.2 Technical Approach (Three Pillars)

1. **Proprietary Data as Alpha**
   - Helios collects 15‑second time‑series from pool inception in a way that is aligned with the oracle, labeller, and trading view of the world.
   - The Data Pipeline Service is optimized for precision and provenance of on‑chain data (decoders, windowed metrics, labels).

2. **Decision-Funnel Runtime Contract**
   - **Current posture:** trading is suspended. Prediction may still run for service health, startup, schema, metrics, and verifier checks, but not as an active trading-decision source.
   - **Next architecture:** `decision_funnel_v1` is the intended production scaffold behind the existing prediction facade. It is ready for PR/merge discussion, not production-active.
   - **Trading boundary:** exact singleton `[1]` remains the live buy signal for any future activation; durable `[0]` rows are audit-only by default; retryable no-decision paths do not write terminal outbox rows.
   - **Runtime family selector:** `FRONTIER_RUNTIME_FAMILY` now has an explicit policy for `legacy_prediction_set`, `frozen_t2_binary`, and `decision_funnel_v1`; the old XGB lane is lineage/compatibility, not current active trading proof.
   - **Activation blocker:** final A/B/C scoring, thresholds, tie-break policy, route-specific exit values, promoted model/sidecar payloads, registry/MODEL_DIR proof, and deployment proof are still required.

3. **Resilient, Crash‑Safe Execution**
   - The Trading Service uses:
     - Database‑backed **Two‑Phase Reservation** for capital.
     - **Three‑Phase Transaction** pattern to keep DB locks extremely short.
     - **Mark‑then‑Execute** for exits.
     - **Scam-gate predicate layer (ADR-165):** `helios/scam_gate/` evaluates `scam_gate_predicates_v1` (blacklisted creator, supply outside pool, same-slot whale, same-slot coordinated) before the buy. `SCAM_GATE_ENABLED=false` is the serving default; async evidence writing is independent and always-on.
     - **Multi-level RPC failover (ADR-168):** trading-side RPC, wallet-cache, startup signature verification, and shared SOL/USD oracle bootstrap all use per-read failover across configured endpoints with bounded retry budgets.
   - Execution supports both direct, on‑chain AMM swap builders and Jupiter‑based routing, with optional Jito/Helius Sender for MEV‑protected sends. PumpSwap pools support a cashback claim path with fail-closed cashback account reads (ADR-167).

---

## 2. Mental Model: How the System Hangs Together

At a high level:

1. The **Data Pipeline Service** (Helius RPC pipeline or legacy Solscan pipeline) discovers pools, decodes on‑chain state, maintains time‑series and labels, and produces a venue‑aligned SOL/USD price via a four‑pool, multi‑protocol oracle.
2. The **Prediction Service** reads from Postgres, builds features, and writes BUY/EXIT predictions into `predictions_outbox`.
3. The **Trading Service** consumes predictions, performs safety and risk checks, executes trades, and manages positions and bankroll.

Keep this runtime snapshot in your head while reading the code:

1. Trading is currently suspended; prediction runtime checks may continue for system health.
2. `decision_funnel_v1` is the next architecture scaffold, not an activated model stack.
3. Trading buys only on exact singleton **`[1]`** and rejects malformed, ambiguous, missing, or stale signals.
4. Durable `[0]` funnel outputs are audit-only by default, while retryable no-decision uses `prediction_funnel_attempts`.
5. Route-specific exit metadata may be propagated only after validation; final route-exit values remain product/R&D activation inputs.
6. Scam-gate evidence writing is **independent of `SCAM_GATE_ENABLED`**: even with serving off, `pool_labels` accumulates audit data through `helios/scam_gate/observability.py`. Flipping the wrong toggle is a real failure mode — read ADR-165 before changing either.

Postgres is both the canonical store and the message bus. Understanding the key tables (`pools`, `pool_timeseries`, `predictions_outbox`, `open_positions`, `executed_trades`, `trading_bankroll`, `capital_reservations`, `pool_labels`) is more important than the details of any single module.

Whenever you change code, ask:

- Which *table(s)* and *invariants* are involved?
- Which *service* is supposed to own the write?
- How is this surfaced or consumed by other services?

---

## 3. System Architecture in Practice

### 3.1 Data Pipeline Service

#### 3.1.1 RPC Pipeline (primary)

- **Entry point:** `helios.orchestrator.rpc_pipeline_orchestrator` (`PIPELINE_PROVIDER=helius`).
- **Core responsibilities:**
  - 15‑second wall‑clock‑aligned cycles driven by `CyclePipeline`.
  - WebSocket subscriptions to Helius for:
    - Pool creation events (e.g., Raydium Initialize2, other AMM programs).
    - Per‑pool swap logs (ray_log, etc.).
  - HTTP RPC for:
    - Full transaction bodies (`getTransaction(jsonParsed)`).
    - On‑chain account state (`getMultipleAccounts(jsonParsed)`), including mint metadata and decimals.

- **Staged pipeline (mental model):**
  - `Discovery` — detect new pools and mints.
  - `SyncState` — ensure we know the latest slot and block time.
  - `TxDrain` — fetch relevant transactions.
  - `PoolFetch` — load account state/snapshots.
  - `Filter` — discard unsupported or invalid pools.
  - `Decimals` — resolve token decimals with DB‑first cache.
  - `Snapshot` — build per‑pool metric snapshots (TVL, volume, unique traders).
  - `Persistence` — write time‑series and windows to Postgres using a source‑aware DAL (`WriteContext(source=RPC_LIVE)`).
  - `Oracle` — update the in‑memory SOL/USD canary via `MultiPoolOracleStage`.
  - `Ops` — heartbeats, metrics, and optional Telegram notifications.

- **Decoders & registry:**
  - A program‑ID registry routes pools to AMM/CLMM decoders.
  - Layouts are centralized (no magic offsets) and Token/Token‑2022‑aware.
  - A TTL‑based probe cache (`DECODER_PROBE_TTL_SECONDS`) avoids repeated failed decodes.
  - Strict decode‑or‑skip: corrupt data is never written to Postgres.

- **Sampling (why you see “skipped” snapshots):**
  - All quote‑allowed pools remain WebSocket‑subscribed.
  - Only a subset are snapshotted via HTTP RPC each cycle:
    - ACTIVE pools every cycle.
    - EARLY pools every N cycles.
    - LATE pools every M cycles.
  - Sampling is controlled via `ENABLE_PER_STATUS_SAMPLING`, `SAMPLE_EARLY_EVERY_N`, `SAMPLE_LATE_EVERY_M` and a persisted cycle index (`ENABLE_CYCLE_INDEX_PERSISTENCE`).

#### 3.1.2 Multi‑Protocol SOL/USD Oracle

- **Committee:**
  - Four SOL/USDC pools:
    - Raydium V4 SOL/USDC.
    - Raydium CLMM SOL/USDC.
    - Meteora DAMM v2 SOL/USDC.
    - Orca Whirlpool SOL/USDC.
  - All committee pools are marked `is_reference_pool=true` in `pools`.

- **Stage & feed:**
  - `MultiPoolOracleStage` computes per‑pool prices from reserves, aggregates via median with outlier rejection, and emits a SOL/USD price and confidence level.
  - A background loop persists this to `pipeline_state` (`sol_usd_oracle_price|timestamp|confidence|pools_used`).
  - Prometheus metrics expose price, confidence, and pool participation.

- **Implication for engineers:**
  - Live trading and pricing logic should treat this oracle as the *single source of truth* for SOL/USD.
  - External vendors (e.g., CoinGecko) are to be used only for offline/backfill tools and non‑critical conversions.

#### 3.1.3 Labeller & Reaper

- **Pool Labeller (`helios/labeller/` + `helios/workers/pool_labeller.py`):**
  - Runs O(1) heuristics on new pools:
    - Same‑block coordination.
    - Supply drain.
    - Supply outside pool.
    - High initial liquidity.
  - Writes labels into `pool_labels` with provenance; each heuristic declares which programs it applies to (e.g., some checks are not meaningful for Pump.fun).

- **Reaper (`helios/workers/reaper.py`):**
  - Periodically scans pools and inactivates those that meet a conservative AND rule:
    - Matured beyond a grace period.
    - Not a reference pool.
    - No open positions.
    - Enough liquidity samples.
    - Median and last K samples below a configured USD threshold.
  - Decisions are recorded inline on `pools` (`manual_inactive`, `reaped_at`, `reaped_reason`, `reaped_meta`).
  - Dry‑run mode logs candidates but does not update `pools`.

As a developer, treat **labeller + reaper** as a pair: labels provide context, reaper makes decisions. Schema changes in one usually require thought in the other.

#### 3.1.4 Legacy Solscan Pipeline

- **Entry point:** `helios.continuous_runner` (`PIPELINE_PROVIDER=solscan`).
- **Behavior:**
  - Pull‑based discovery and collection against Solscan Pro.
  - Tiered lifecycle (`ACTIVE`, `EARLY_COOLDOWN`, `LATE_COOLDOWN`) controlling how frequently pools are monitored.
  - Was used for the initial dataset and model training.
  - Kept as a fallback path; some legacy config keys and tables still assume its presence.
  - As of Dec 2025, the default pipeline provider has changed from `solscan` to `helius`.

You typically do **not** add new features to the Solscan pipeline; treat it as maintenance/compatibility only.

### 3.2 Prediction Service

- **Entry point:** `helios.prediction.main`.
- **Workers:**
  - Frontier worker:
    - Finds pools at T+15 minutes with sufficient data.
    - Builds features from `*_timeseries` tables.
    - Writes BUY signals into `predictions_outbox`.
  - Exit worker:
    - Finds existing predictions that reach T+30 minutes.
    - Produces exit targets/archetypes and updates the same row.

- **Models & artifacts:**
  - Stored and versioned in a `model_registry` table.
  - Loaded via `ModelLoader` with SHA‑256 checksum verification.
  - The old XGB bundle is inactive lineage and expected to be superseded.
  - The `decision_funnel_v1` scaffold validates a promoted manifest, model artifacts, and sidecar packages before startup activation.
  - Active funnel outcomes still collapse to the existing storage-facing contract: `[1]` claimable buy, `[0]` audit-only no-buy, or retryable no-terminal state.

As a rule of thumb:

- Changes to feature definitions must be reflected both in training and in the live `PredictionEngine`.
- Any new model version should be introduced via promoted manifest/model/sidecar artifacts, registry entries, and config flags, not hardcoded IDs.
- If you see FAISS-specific frontier assumptions in older docs or code comments, treat them as historical unless the active bundle explicitly requires `winner_neighbor_ratio`.

### 3.3 Trading Service

- **Entry point:** `helios.trading.main`.
- **Core loops:**
  - `TradingWorker` — consumes predictions and executes trades using a Three‑Phase Transaction pattern.
  - `PositionEnrichmentTask` — optional legacy enrichment path that attaches exit targets to open positions once the Exit model has produced them.
  - `PriceMonitorTask` — runs the mark‑then‑execute exit loop.

- **Execution model:**
  - `TradeExecutor` (modular executor package, aliasing the old `JupiterExecutor`) orchestrates:
    - Quote fetching (direct vs Jupiter).
    - Instruction construction.
    - Transaction submission (standard RPC vs Jito/Helius Sender).
  - Direct swaps (`SWAP_PROVIDER=direct`) use on‑chain AMM builders in `helios/trading/direct_swap/`.
  - Jupiter swaps (`SWAP_PROVIDER=jupiter`) request a pre‑built transaction from Jupiter.
  - Jito/Helius Sender (`helios/trading/jito/`) provides optional MEV protection with an adaptive tip strategy.

- **Bankroll & inventory:**
  - `trading_bankroll` holds the USD bankroll.
  - `capital_reservations` implements a Two‑Phase Reservation Protocol:
    - PENDING → COMMITTED → ROLLED_BACK.
  - `trading_inventory_log` tracks SOL/USDC balances and NAV over time.
  - `ENABLE_SOL_INPUT` toggles SOL‑denominated trading for SOL‑quoted pools while keeping risk/PnL in USD.

- **Security:**
  - Pre‑trade token safety checks are performed by `TokenSafetyChecker`:
    - Uses mint account fields (freeze authority, mint authority, Token‑2022 extensions).
    - Uses empirical honeypot signals from swap history.
  - External providers (TokenSniffer, RugCheck) are optional fallbacks configured via `TOKENSNIFFER_ENABLED`, `RUGCHECK_ENABLED`.

- **Live decision contract:**
  - `DecisionAndRiskEngine.should_buy` is where the full live gate is enforced:
    - prediction set must equal `{1}`
    - ambiguous `[0, 1]` is rejected
    - `entry_liquidity_usd` must be present and at least `5000`
    - current liquidity, freshness, bankroll, and security checks still apply
    - the scam-gate predicate layer runs here when `SCAM_GATE_ENABLED=true`; when serving is off, predicates only emit evidence (ADR-165)
  - `OpenPositionRegistry` seeds new positions with `target_multiple=4.0` and `max_hold_hours=6` in the direct S1 path.
  - `PriceMonitorTask` exits when target or timeout is reached; stop-loss remains an explicit operator overlay, not part of the canonical default posture.

- **Scam-gate predicate layer (`helios/scam_gate/`):**
  - `predicates.py` exports `scam_gate_predicates_v1` with four labels: `scam:blacklisted_creator`, `scam:supply_outside_pool`, `scam:same_slot_whale`, `scam:same_slot_coordinated`.
  - `blacklist_builder.py`, `pool_creator_resolver.py`, and `cex_wallets.py` form the offline operator path that produces the active blacklist version.
  - `observability.py` writes evidence whether or not serving is on; `console_monitor.py` is the live operator stream.

When working on Trading, always reason about:

- What happens if a process dies **between** DB write and on‑chain send, or vice versa.
- Whether a new code path respects the reservation protocol and inventory invariants.

### 3.4 ML Lab Research Control Plane

`dev/ml_lab/` is a peer of the runtime services for research, training, and evaluation. It is offline-only — runtime never imports from it — but its frozen artifacts, registry entries, metadata sidecars, replay contracts, package evidence, and model bundles are how runtime promotion candidates become auditable.

- **Entry points:** `dev/ml_lab/scripts/` for CLI seams (dataset freeze, target/label materialization, splits, feature frames, sidecar materialization, package validation, pipeline runs, sweeps, comparison); `dev/ml_lab/lib/` for the library surface; `dev/ml_lab/CONTEXT.md` and `dev/ml_lab/README.md` for operating rules.
- **Pipeline executor & stages framework:** Composable DAG built from `PredictionStageSpec`, `EnsembleStageSpec`, `DecisionStageSpec`, `StageEvaluatorSpec`, and `PipelineEvaluatorSpec`. Artifact reuse is keyed by semantic fingerprint, so unchanged upstream stages skip recomputation. Manifests record preprocessing provenance fields for audit.
- **Training policies & sample weighting:** `mode = full_fit | oof_kfold` with `group_key`, `n_splits`, `stratify_field`, optional `final_refit`. Sample weighting modes: `none`, `balanced_binary`, `column_value`, `balanced_binary_x_column_value`.
- **Sweeps & research families:** `run_sweep.py` runs a `base_pipeline` against a list of `variants` (each with arbitrary override keys), with optional `comparison_baseline` against a named benchmark or explicit run_id. Research families bind cutoff_minutes, target recipes, split profiles, feature profiles (with aggregation windows), and label views; cutoff is templated via the `{cutoff}` token.
- **Ensembles:** Pluggable combination policies — `weighted_score` (normalized weight dict), `rank_average`, `vote` (with optional `minimum_votes` quorum). Heads must be compatible (same row set); ensemble inputs are explicit `HeadRef` (`stage_id` + `head_id`) lists, not implicit.
- **Calibration & conformal:** Platt calibration with split-safe slices (degenerate single-class slices fall back to a constant calibrator); split-conformal sets with an `alpha` selector and the `ceil((n+1)(1−α))/n` quantile rule; output flows through `aux_payload` JSON merged into predictions.
- **Relational / FAISS retrieval:** Fit-time-only neighbor features. FAISS knobs: backend (`flat | ivf`), distance metric (`l2 | cosine`), input scaling (`none | zscore`), `k`, `self_exclusion`. KMeans variant with `n_clusters`, `init`, `n_init`, `max_iter`, scaling. Fitted state is immutable and tagged with `relational_state_fingerprint`; sidecars persist per transform.
- **Semantic sidecar packages:** Recipes declare algorithm/input/output mechanics; sidecar state and frame manifests bind learned-state lifecycle and target-blind materialization; semantic contracts declare component role, packageability, feature-time class, and decision power; decision stacks declare routing, terminal reason columns, and denominator reconciliation. A sidecar can feed feature frames only after `validate_sidecar_package.py` proves the mechanical and semantic package.
- **Split evidence:** `seeded_holdout` and `temporal_holdout` are distinct claims. Temporal V1 uses `chronological_cut`, frozen raw `pool_metadata.created_time`, fixed UTC boundaries, fail-closed timestamp handling, and manifest-backed target-free assignment proof.
- **Labeling abstraction:** Multi-seam — target matrices materialized from windows + pool timeseries (with 15s aliasing), imported CSV/TXT label sources tracked by SHA-256, label views combining them with parquet-shape validation at write time. `manual_override_sources` fails closed until implemented.
- **Target recipes:** `r_realizable_custom` family parameterized by cutoff, persistence rule, price columns, and liquidity thresholds; written to export-scoped target matrices.
- **Dataset bundles:** `LocalBackfillSourceBundleSpec` (membership oracle + raw windows/timeseries) for the historical backfill path; `ProdDbDense15sSourceBundleSpec` for read-only prod DB pulls. Prod-dense exports **mandate** closed `volume_windows_15s` for activity and `pool_timeseries` as as-of state, with `pt_*_snapshot` audit-column renaming.
- **Evaluation:** AP, ROC-AUC, log_loss, top-k precision (auto-scaled `k = ceil(√n)`), F1, confusion. Decision boundaries: `threshold | top_k | budget | rule (deferred)`. `compare.py` benchmarks against named registry entries or explicit run_ids; reports embed dataset-prevalence notes so an enriched dataset isn't read as live prevalence.
- **Replay contracts & filtered universes:** `specs/replay_contracts/` are no-training source-artifact replay controls (not promotion evidence). `specs/filtered_universes/` defines immutable tradeable-universe siblings with explicit denominator and fingerprint disclosure.

The pathway from research to runtime is: train + evaluate in ML Lab → freeze a model bundle → register in `model_registry` (checksummed) → runtime loads it via `ModelLoader`. Replay contracts let you re-execute a frozen artifact against new data without re-training, which is the canonical safe-evaluation seam.
For the current ML Lab control-plane truth, start with [ML Lab Research Control Plane](../knowledge/research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md).

---

## 4. Core Capabilities & Operational Characteristics

This section summarizes what the system **must** provide beyond “it compiles and runs”.

- **High‑Quality Signals**
  - Feature construction is deterministic and reproducible from DB contents.
  - Models are versioned and checksummed; loading is deterministic.
  - `decision_funnel_v1` terminal decisions collapse to the existing prediction set boundary; exact singleton `[1]` is the live buy signal for any future activation.
  - Raw probabilities and per-stage traces are observability/audit material, not hidden trading overlays.

- **Resilient Execution**
  - Trading runs multiple workers concurrently via `SKIP LOCKED`.
  - External APIs are wrapped in circuit breakers to avoid cascading failures.
  - Critical failure modes (e.g., RPC outage, oracle issues) are explicitly guarded with kill switches and configuration flags.

- **Observability**
  - Every major component exposes Prometheus metrics:
    - RPC pipeline: WS state, RPC latencies, cycle durations, snapshot success/skip/error counts.
    - Prediction: counts/latencies per model and phase.
    - Trading: decision counts, execution outcomes, Jito path usage, error breakdown.
  - Important control signals (e.g., reaper candidates, labeller labels, oracle confidence) are visible via logs and metrics.
  - ML lab run artifacts have a separate local inspection surface: the Model Observatory. Start it from repo root with `.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710`, then open `http://127.0.0.1:8710/`.

- **Type‑Safe, Config‑Driven Design**
  - `AppConfig` is the single source of truth for configuration.
  - External inputs should be parsed/validated early (Pydantic models, TypedDicts).
  - Runtime behavior is driven by feature flags and environment variables, not hardcoded branching.

---

## 5. Key Technical Decisions & Trade‑offs (Developer View)

This is a curated subset of architectural decisions seen from a “how should I code” perspective.

- **Postgres as Message Bus**
  - *Implication:* When you introduce a new cross‑service integration, you probably add/extend a table and wire it through DAL classes rather than adding a message queue.

- **Prediction Outbox as Decision Contract**
  - *Implication:* Changes to live strategy often mean changing what is written to or enforced from `predictions_outbox` (`buy_prediction_set`, `entry_liquidity_usd`, optional `exit_bucket`), not just changing model code.

- **Staged RPC Pipeline**
  - *Implication:* New pipeline behavior usually belongs in a dedicated stage or state manager, not as ad‑hoc logic in a monolithic loop.

- **Four‑Pool Multi‑Protocol Oracle**
  - *Implication:* New pricing logic should respect the oracle as the source of SOL/USD truth; avoid inline vendor calls in business logic.

- **Direct AMM Builders vs Jupiter**
  - *Implication:* Single‑pool swaps should trend toward the direct path; Jupiter remains for multi‑hop routing. If you add a new AMM, you probably add a decoder + direct swap builder and then wire it into the registry.

- **Two‑Phase Reservation & Mark‑then‑Execute**
  - *Implication:* Any new trading flow (e.g., partial exits, stop‑loss variants) must integrate with reservations and avoid long‑running transactions.

- **In‑House Security First**
  - *Implication:* Default is “use TokenSafetyChecker”; external providers are optional. New security logic should build on in‑house primitives.

- **Labeller + Reaper**
  - *Implication:* If you add a new pool risk heuristic, you probably add a label type and update kill principles, not inline “if suspicious: skip” logic in random places.

---

## 6. Working in This Codebase

When you start a change, it’s useful to answer a few questions up front:

1. **Which service boundary am I crossing (if any)?**
   - If you find yourself editing both Trading and Prediction, consider whether a new table/column or DAL method is the right abstraction.

2. **Which invariants am I touching?**
   - Bankroll invariants (no double‑spend).
   - Oracle invariants (no inline vendor pricing in trading paths).
   - Time‑series invariants (Monotonic timestamps; 15‑second cadence semantics).

3. **How will this surface operationally?**
   - Are there metrics, logs, or alerts for this new behavior?
   - Is there a feature flag to disable it quickly if needed?

4. **Where should tests live?**
   - For most changes, you want:
     - A unit test close to the module.
     - A small integration test that crosses the key boundary (e.g., DAL → DB, pipeline stage → DB, trading worker → DB).

---

## 7. Pointers and Next Steps

If you are new to Helios and want to ramp up:

  - Start with:
  - [Architecture Overview](./da3349d4a7994708_architecture_overview.md) (this primer assumes you’ve at least skimmed it).
  - [Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) (scaffold versus activation truth).
  - [XGB Decision Layer S1](../knowledge/prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md) (superseded XGB lineage).
  - [XGB Buy Runtime Decision](../knowledge/prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md) (superseded buy-model lineage and runtime semantics).
  - [XGB Sell-Side Posture](../knowledge/trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md) (superseded XGB sell posture lineage).
  - [Render Tiny-Live Deployment Plan](../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md) (deployment lineage; requires decision-funnel activation proof before use as live activation guidance).
  - [Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md) (local visual workflow for ML lab run artifacts).
  - Multi‑currency and direct swap specs/KBs for trading behavior.

Then, pick one path and trace it end‑to‑end in code:

- From pool creation → timeseries → Frontier prediction → Trading decision → open position.
- Or, from a position’s creation → monitoring → exit → final P&L.

Once those flows are comfortable, most new features fit naturally into one of:

- New fields/derived metrics in the pipeline.
- New model versions or features in Prediction.
- New execution paths, risk checks, or accounting details in Trading.

This primer is deliberately high‑level; for schema‑level or configuration detail, use the architecture overview and the code (`helios/config.py`, DAL modules, and the workers) as the final source of truth.
