---
id: da3349d4a7994708
alias: shoot orphan october large mango buzz
kind: architecture
title: "Architecture Overview: Project Helios"
created: 2025-11-12
updated: 2026-05-11
version: "2.10.0"
status: pre-production
summary: "Current Helios runtime architecture, suspended trading posture, decision_funnel_v1 scaffold, post-v0.10.0 capability wave, Model Observatory, and ML Lab semantic-sidecar research control plane."
links:
  - rel: see_also
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 8512427664be4b3c
    note: "Render tiny-live deployment plan"
  - rel: see_also
    id: cafefb74ec1cad32
    note: "Phase 1 observability stack runbook"
  - rel: see_also
    id: e08668c62ddb1bd5
    note: "Model Observatory local runbook"
---

# Architecture Overview: Project Helios

## 1. Introduction

Project Helios is a pre-production Solana trading system. The current runtime posture is intentionally suspended for trading while the prediction architecture moves from the old XGB lane to the `decision_funnel_v1` scaffold.

- data collection and enrichment from the Helius/RPC pipeline
- prediction service health and verifier checks may continue
- live trading decisions are not currently active
- `decision_funnel_v1` is the intended next production architecture scaffold, not an activated production model stack

The current decision-funnel scaffold preserves these boundaries:

- exact singleton `[1]` remains the live buy signal for any future activation
- durable `[0]` rows are audit-only by default
- retryable no-decision paths do not write terminal outbox rows
- route-specific exit metadata can be carried only as validated resolved metadata

Production activation remains blocked on promoted decision-funnel manifest/model/sidecar artifacts, `model_registry` / `MODEL_DIR` verifier proof, final A/B/C scoring and thresholds, final tie-break policy, final route-specific exit values, and deployment/runbook proof.

The XGB pages remain useful lineage for the previous promotion lane. The old deployed XGB artifacts are inactive and expected to be superseded; they should not be read as currently making live trading decisions.

Operator note: observability is intentionally split between `helios-dashboard` for fast, glanceable mobile/browser checks and Grafana for deeper dashboarding, history, and alert-oriented investigation.

## 2. System Overview

Helios is a three-service system with PostgreSQL as both durable storage and a transactional message bus.

### 2.1 Core Services

- Data Pipeline Service
  - canonical entrypoint: `helios.orchestrator.rpc_main`
  - runtime engine: `helios.orchestrator.rpc_pipeline_orchestrator`
  - responsibilities:
    - discover pools
    - collect 15-second pool snapshots
    - maintain windowed metrics and lifecycle state
    - maintain the internal SOL/USD oracle
- Prediction Service
  - entrypoint: `helios.prediction.main`
  - responsibilities:
    - build features for frontier predictions
    - preflight the configured runtime family
    - run the `decision_funnel_v1` scaffold through the existing prediction facade when explicitly configured
    - write terminal BUY/no-buy outputs into `predictions_outbox`
    - keep retryable decision-funnel no-decision state out of terminal outbox rows
- Trading Service
  - entrypoint: `helios.trading.main`
  - responsibilities:
    - claim predictions with `SKIP LOCKED`
    - enforce bankroll, security, liquidity, and scam-gate predicate gates
    - execute buys and exits
    - manage position lifecycle and reconciliation
  - direct-swap surface: `SWAP_PROVIDER=direct` is the production hot path through `helios/trading/direct_swap/builders/` (Raydium V4, Raydium CPMM, Meteora DAMM v2, Pumpswap with cashback support per ADR-167); Jupiter remains the maintenance/fallback path
  - scam-gate predicate layer (ADR-165): `helios/scam_gate/` runs `scam_gate_predicates_v1` (blacklisted creator, supply outside pool, same-slot whale, same-slot coordinated). `SCAM_GATE_ENABLED=false` is the serving default; async evidence writing is always on.
  - frontier runtime family: the prediction service supports `legacy_prediction_set`, `frozen_t2_binary`, and the new `decision_funnel_v1` scaffold. The old XGB family remains compatibility/lineage, not proof of active trading.
  - multi-level RPC failover (ADR-168): trading-side RPC, wallet-cache, startup signature verification, and shared SOL/USD oracle bootstrap all use per-read failover across configured endpoints with bounded retry budgets

### 2.2 Communication Model

- PostgreSQL remains the integration point between services.
- Prediction communicates to trading through `predictions_outbox`.
- No external message queue is required for the current service shape or the decision-funnel scaffold.
- Observability is intentionally separate from business flow:
  - metrics and health endpoints should degrade safely if Prometheus or Grafana are unavailable
  - `METRICS_ENABLED=false` disables live metric registration, updates, and exposition without changing business/runtime paths
  - observability must not block the primary service loops

## 3. End-to-End Runtime Flow

1. The RPC pipeline discovers and tracks pools, enriches them, and persists snapshots plus derived windows.
2. The prediction service may run health and verifier paths while trading is suspended. Under explicit `decision_funnel_v1` activation, it verifies the manifest and emits terminal funnel outcomes into `predictions_outbox`.
3. Trading is currently suspended. When re-enabled, it claims only trading-claimable predictions, evaluates the scam-gate predicate layer (ADR-165; default-off serving but always-on evidence writing), rejects anything outside the live singleton-buy boundary, and executes approved trades.
4. Direct-swap execution routes through the AMM-specific builder under `helios/trading/direct_swap/builders/`; Pumpswap pools support the cashback claim path per ADR-167.
5. Position monitoring drives direct `4x + 6h timeout` exits.

The legacy Solscan runner remains in-repo as fallback and lineage material, but the Helius/RPC path is the default operational route.

## 4. Deployment View

Render remains the target platform for the current tracked deployment shape.

### 4.1 Runtime Topology

- `helios-pipeline`
  - Render private service
  - start command: `python -m helios.orchestrator.rpc_main`
  - metrics port: `9002`
- `helios-prediction`
  - Render private service
  - start command: `python -m helios.prediction.main`
  - metrics port: `9001`
  - may run for health/runtime checks while trading is suspended
- `helios-trading`
  - Render private service
  - start command: `python -m helios.trading.main`
  - metrics port: `9000`
  - trading activation remains intentionally blocked until the deployment/runbook proof is complete
- `helios-prometheus`
  - Render private service
  - repo-owned scrape config under `deploy/observability/prometheus/`
  - persistent disk-backed TSDB under `/var/data`
- `helios-grafana`
  - Render web service
  - repo-owned provisioning under `deploy/observability/grafana/`
  - operator-facing dashboards and baseline alerts
- `helios-dashboard`
  - Render web service
  - repo-owned Rust crate and Docker packaging under `deploy/observability/dashboard/`
  - lightweight companion surface for fast service-health, pipeline, trading, and connectivity checks

### 4.2 Local Smoke Topology

- `deploy/docker-compose.yml` is the phase-1 observability smoke stack.
- the default compose file contains only `helios-prometheus` and `helios-grafana`
- the default smoke path intentionally excludes `postgres`, `migrations`, and Helios app services, so it does not consume `DATABASE_URL` or optional app env for business services
- `helios-dashboard` is validated separately via its own crate tests and repo-root Docker build; it is intentionally not part of the default compose smoke
- `deploy/docker-compose.helios-stack.yml` plus `--profile helios-stack` is the separate opt-in local Helios runtime path
- It mirrors the Render discovery hostnames with Compose network aliases.
- The local smoke stack is meant to validate:
  - Prometheus config rendering
  - Grafana datasource/dashboard/alert provisioning
  - dashboard loading without manual datasource edits

## 5. Observability and Operations

### 5.1 Metrics Surface

Each long-running service exposes Prometheus metrics via a small FastAPI metrics server.

`METRICS_ENABLED=true` is the normal live posture. `METRICS_ENABLED=false` keeps live-service metrics listeners bound, returns the disabled exposition body `# metrics disabled\n`, skips live registry generation, and routes metric writes through no-op primitives. Historical backfill has no HTTP exporter, but its `backfill` metrics namespace now uses the same enabled/disabled factory seam.

- RPC pipeline metrics include:
  - `helios_rpc_cycle_duration_seconds`
  - `helios_rpc_snapshots_success_total`
  - `helios_rpc_snapshot_errors_total{reason}`
  - `helios_rpc_slot_lag`
  - `helios_rpc_monitored_pools`
  - supporting stage and RPC/WebSocket metrics
- Prediction metrics include:
  - `helios_prediction_frontier_predictions_total`
  - `helios_prediction_exit_predictions_total`
  - `helios_prediction_errors_total{type}`
  - `helios_prediction_latency_seconds{kind}`
- Trading metrics include:
  - `helios_trading_buys_executed_total`
  - `helios_trading_sells_executed_total`
  - `helios_trading_executor_errors_total{type}`
  - `helios_trading_critical_errors_total{type}`
  - bankroll, inventory, and liquidity-gate gauges/counters

### 5.2 Health Semantics

The phase-1 `/health` endpoints are intentionally minimal and cheap.

- Before the metrics HTTP server finishes its own setup, `/health` returns `503` with:
  - `status: starting`
  - `reason: metrics_http_server_not_initialized`
- After setup, `/health` returns `200` with:
  - `service`
  - `initialized`
  - `metrics_enabled`
  - `metrics_port`
- These endpoints are not deep dependency probes. They do not attempt to orchestrate DB, RPC, or worker-loop readiness.

### 5.3 Operator Surfaces

Phase 1 keeps the operator surfaces intentionally split between deep-dive and glanceable views:

- Grafana:
  - dashboard: `Helios Overview`
    - target availability
    - pipeline cycles and snapshots
    - RPC cycle duration, slot lag, and monitored pools
  - dashboard: `Helios Service Activity`
    - prediction activity and errors
    - trading activity and errors
- Lightweight dashboard:
  - service: `helios-dashboard`
  - Basic-auth Axum proxy over private Prometheus
  - curated metrics for service health, pipeline activity, trading posture, and connectivity
  - self-hosted IBM Plex Mono assets with a single responsive HTML page for phone/browser use
- alert rules:
  - scrape target down
  - RPC pipeline stalled
- alert routing:
  - one placeholder/default receiver only
  - no sophisticated routing tree in phase 1

For operator procedure and verification steps, use [Phase 1 Observability Stack Runbook](../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md).

### 5.4 Local Model Observatory

The Model Observatory is a local research/inspection surface for ML lab artifacts, not a deployed production service.

- service code: `deploy/observability/observatory/`
- frontend: static vanilla JS served by the same FastAPI app
- data source: read-only filesystem access to `dev/ml_lab` run, prediction, label, and feature-frame artifacts
- local URL: `http://127.0.0.1:8710/`
- start command: `.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710`
- primary views: scorecard, confusion matrix, conformal metrics, threshold economics/PnL estimation, pool drill-down, and run comparison

For startup and smoke checks, use [Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md).

## 6. ML Lab Research Plane

`dev/ml_lab/` is the offline research, training, and evaluation control plane. It is a peer of the runtime services in scope but is **not** imported by them; the seam between them is frozen artifacts, registry entries, metadata sidecars, replay contracts, label views, target matrices, package evidence, and model bundles.

- **Position in the system:** runtime services consume `model_registry` entries and replay contracts that ML Lab produces; ML Lab reads runtime artifacts (windows, timeseries, pool labels) read-only via the prod-dense source bundle. There is no live network or shared state.
- **Library and entry-point surface:**
  - `dev/ml_lab/lib/` holds the research library: pipeline executor, stages, sweeps, ensembles, calibration/conformal, relational/FAISS retrieval, labeling, target builders, evaluators, comparison, sidecar materialization, sidecar package validation, and temporal split proof.
  - `dev/ml_lab/scripts/` exposes the canonical CLI seams: `freeze_dataset`, `export_prod_dense_15s`, `validate_dense_activity_contract`, `materialize_dense_grid`, `materialize_target_matrix`, `import_label_source`, `materialize_label_view`, `build_review_queue`, `make_pool_splits`, `build_feature_frame`, `materialize_sidecar`, `validate_sidecar_package`, `run_pipeline`, `run_sweep`, `compare_runs`, `validate_specs`.
  - `dev/ml_lab/specs/`, `spec_sources/`, and `registry/` hold the immutable declarative inputs (datasets, target recipes, label sources, label views, splits, features, pipelines, sweeps, ensembles, decisions, evaluators, replay contracts, filtered universes, sidecar recipes, semantic contracts, decision stacks).
- **Pipeline executor:** composable DAG with `PredictionStageSpec`, `EnsembleStageSpec`, `DecisionStageSpec`, `StageEvaluatorSpec`, and `PipelineEvaluatorSpec`. Artifact reuse is keyed by semantic fingerprint; manifests record preprocessing provenance, source-data fingerprints, and partition-safety metadata for audit.
- **Parametrization surface (selected):**
  - training policies: `full_fit | oof_kfold` with group_key, n_splits, stratify_field, optional final_refit
  - sample weighting: `none | balanced_binary | column_value | balanced_binary_x_column_value`
  - ensemble policies: `weighted_score | rank_average | vote (with quorum)`
  - calibration: Platt with split-safe slices
  - conformal: split-conformal sets with `alpha` selector and `ceil((n+1)(1−α))/n` quantile
  - FAISS: backend (`flat | ivf`), distance metric (`l2 | cosine`), input scaling, k, self_exclusion
  - KMeans: n_clusters, init, n_init, max_iter, scaling
  - decision boundaries: `threshold | top_k | budget | rule (deferred)`
  - evaluator metrics: AP, ROC-AUC, log_loss, top-k precision (auto-scaled `k = ceil(√n)`), F1, confusion
- **Dataset bundles:** `LocalBackfillSourceBundleSpec` (membership oracle + raw windows/timeseries) for the historical path; `ProdDbDense15sSourceBundleSpec` for read-only prod DB pulls. Prod-dense exports mandate closed `volume_windows_15s` for activity and `pool_timeseries` as as-of state, with `pt_*_snapshot` audit-column renaming. Source-contract validation runs separately from materialization.
- **Labeling abstraction:** target matrices materialized from windows + pool timeseries (with 15s aliasing); imported CSV/TXT label sources tracked by SHA-256; label views combining them with parquet-shape validation at write time. `manual_override_sources` fails closed until implemented.
- **Replay contracts and filtered universes:** `specs/replay_contracts/` are no-training source-artifact replay controls (not promotion evidence). `specs/filtered_universes/` defines immutable tradeable-universe siblings with explicit denominator and fingerprint disclosure.
- **Semantic sidecar packages:** `specs/sidecar_recipes/`, `specs/semantic_contracts/`, and `specs/decision_stacks/` separate mechanical sidecar replayability from semantic permission and funnel routing. `materialize_sidecar.py` creates sidecar state/frame manifests; `validate_sidecar_package.py` proves lifecycle, target-blind audits, fit/score disjointness, route evidence, terminal reasons, and denominator reconciliation before feature-frame consumption.
- **Split evidence:** seeded splits remain `seeded_holdout`; temporal claims require `chronological_cut` manifests with `temporal_holdout` evidence from frozen raw `pool_metadata.created_time`, fixed UTC boundaries, fail-closed timestamp handling, and target-free assignment proof.
- **Inspection surface:** the Local Model Observatory in §5.4 reads ML Lab outputs (run manifests, predictions, labels, feature frames) for visual review, threshold economics, and run comparison.

For working rules and the canonical command chain, see [ML Lab README](../../dev/ml_lab/README.md), [ML Lab Context](../../dev/ml_lab/CONTEXT.md), and [ML Lab Research Control Plane](../knowledge/research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md).

## 7. Configuration Highlights

All runtime configuration flows through `helios/config.py`.

Key observability-related settings:

- `METRICS_ENABLED`: true for normal live Prometheus registration/exposition; false for no-op metric registration/updates plus disabled `/metrics` exposition where an HTTP metrics server exists.
- `METRICS_HTTP_HOST`
- `METRICS_HTTP_PORT`
- `TRADING_METRICS_HTTP_PORT`
- `PREDICTION_METRICS_HTTP_PORT`
- `RPC_METRICS_HTTP_PORT`

Key live-path settings:

- `PIPELINE_PROVIDER=helius`
- `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1` selects the new scaffold when an activation pass explicitly configures it; legacy `legacy_prediction_set` and `frozen_t2_binary` remain supported compatibility/staged families
- `PREDICTION_FUNNEL_ARTIFACT_NAME=decision_funnel_v1_manifest`
- `FRONTIER_USE_FAISS=false` remains true for legacy XGB lineage, but `decision_funnel_v1` uses manifest/model/sidecar verification instead of FAISS
- `FRONTIER_RUNTIME_METADATA_PATH` — JSON metadata sidecar for the Frozen T2 family (`model_id`, `cutoff_minutes`, `feature_cols`, named production thresholds, `production_max_hold_minutes`)
- `ENABLE_EXIT_MODEL_PREDICTIONS=false` for `decision_funnel_v1`
- `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false`
- `S1_TARGET_MULTIPLE=4.0` and `S1_MAX_HOLD_HOURS=6` remain legacy XGB defaults, not final decision-funnel route-exit values
- `SWAP_PROVIDER=direct` (production hot path; Jupiter is fallback per ADR-163)

Scam-gate (ADR-165) settings:

- `SCAM_GATE_ENABLED=false` — serving default; flip to `true` only after the active blacklist version has been validated on live evidence
- `SCAM_GATE_ACTIVE_BLACKLIST_VERSION` — the blacklist version the serving layer consumes
- `SCAM_GATE_ENABLE_BLACKLIST_CREATOR`, `SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL`, `SCAM_GATE_ENABLE_SAME_SLOT_WHALE`, `SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED` — per-rule kill switches
- `SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO`, `SCAM_GATE_SUPPLY_EVIDENCE_RATIO`, `SCAM_GATE_SAME_SLOT_WINDOW_SLOTS`, `SCAM_GATE_SAME_SLOT_WHALE_USD`, `SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS`, `SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD`, `SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON` — per-rule thresholds shared between serving and async-evidence paths

## 8. References

- [Project Helios README](../../README.md)
- [Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md)
- [Render Tiny-Live Deployment Plan](../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)
- [Phase 1 Observability Stack Runbook](../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md)
- [Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md)
- [Prometheus Metrics KB](../knowledge/85cc54d2832a496a_kb_prometheus_metrics.md)
