---
id: da3349d4a7994708
alias: "surface olympic inside execute nerve lottery"
kind: architecture
title: "Architecture Overview: Project Helios"
created: 2025-11-12
updated: 2026-11-28
summary: "Helios runtime architecture in the reference configuration: three services on PostgreSQL, the decision_funnel_v1 scaffold, Render deployment, observability, the Model Observatory and the ML Lab research control plane."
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

# Architecture overview: Project Helios

Helios is a pre-production Solana trading system. Three services (data
pipeline, prediction and trading) share one PostgreSQL database, which is
both their durable storage and their transactional message bus. This page
describes the runtime in its reference configuration, the code plus its
shipped defaults: what each service does, how the services connect, how they
were deployed and observed, and where the offline ML Lab fits.

To learn how to work in the code, read the
[engineering primer](536ea7cf2baf447f_engineering_primer.md).

## Reference configuration

- New trading entries are off by default. With `TRADING_ENABLED=false` the
  trading service does not start its trading worker, so there are no
  entries, no startup reservation reconciliation, no stale-claim reaping and
  no wallet rebalancing. The price monitor's exits and position monitoring
  still run.
- `TRADING_DRY_RUN` defaults to `true` and gates entry buys only: it skips
  each entry buy even with entries enabled. Exits still execute, and so do
  the trading worker's wallet-rebalance swaps once entries are enabled.
- The data pipeline and the prediction service run independently of
  `TRADING_ENABLED`.
- The prediction service runs the `legacy_prediction_set` runtime family by
  default. That family loads the XGB-040 pair of the previous promotion
  lane, `frontier_model_xgb_buy_v1` and
  `frontier_threshold_gate_xgb_raw_balanced_040_v1`, through
  `model_registry`. This distribution ships no trained artifacts, and
  startup stops if either artifact, or `feature_order.json` under
  `MODEL_DIR`, is missing.
- `decision_funnel_v1` is the intended next production architecture: a
  scaffold, not an activated production model stack. It runs only with
  `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1`.

Activation needs promoted decision-funnel manifest, model and sidecar
artifacts; `model_registry` / `MODEL_DIR` verifier proof; final A/B/C
scoring and thresholds; the final tie-break policy; final route-specific exit
values; and deployment and runbook proof.

The XGB pages remain useful lineage for the previous promotion lane.

The decision-funnel scaffold keeps these boundaries:

- exact singleton `[1]` remains the live buy signal for any future
  activation;
- durable `[0]` rows are audit-only by default;
- retryable no-decision paths write no terminal outbox rows;
- route-specific exit metadata is carried only as validated, resolved
  metadata.

## Services

```mermaid
flowchart TB
    grafana["Grafana"] --> prom["Prometheus"]
    dashboard["helios-dashboard"] --> prom
    prom -. "scrape" .-> pipeline["Data pipeline"]
    prom -. "scrape" .-> prediction["Prediction"]
    prom -. "scrape" .-> trading["Trading"]
    pipeline --> pg[("PostgreSQL")]
    prediction <--> pg
    trading <--> pg
```

| Service | Entry point | Responsibilities |
| :-- | :-- | :-- |
| Data pipeline | `helios.orchestrator.rpc_main` (runtime engine: `helios.orchestrator.rpc_pipeline_orchestrator`) | Discover pools; collect 15-second pool snapshots; maintain windowed metrics and lifecycle state; maintain the internal SOL/USD oracle |
| Prediction | `helios.prediction.main` | Build features for frontier predictions; preflight the configured runtime family; run the `decision_funnel_v1` scaffold through the existing prediction facade when explicitly configured; write terminal BUY/no-buy outputs to `predictions_outbox`; keep retryable decision-funnel no-decision state out of terminal outbox rows |
| Trading | `helios.trading.main` | Claim predictions with `SKIP LOCKED`; enforce bankroll, security, liquidity and scam-gate predicate gates; execute buys and exits; manage position lifecycle and reconciliation |

Further detail on the trading and prediction surfaces:

- **Direct swaps.** `SWAP_PROVIDER=direct` is the production hot path,
  through `helios/trading/direct_swap/builders/` (Raydium V4, Raydium CPMM,
  Meteora DAMM v2, and Pumpswap with cashback support per ADR-167). Jupiter
  remains the maintenance and fallback path.
- **Scam gate (ADR-165).** `helios/scam_gate/` runs `scam_gate_predicates_v1`:
  blacklisted creator, supply outside pool, same-slot whale, same-slot
  coordinated. `SCAM_GATE_ENABLED=false` is the serving default; async
  evidence writing is always on.
- **Runtime families.** The prediction service supports
  `legacy_prediction_set`, `frozen_t2_binary` and the new
  `decision_funnel_v1` scaffold. `legacy_prediction_set` is the default; its
  artifact-name defaults load the XGB-040 pair of the previous promotion
  lane.
- **RPC failover (ADR-168).** Trading-side RPC, the wallet cache, startup
  signature verification and the shared SOL/USD oracle bootstrap all fail
  over per read across configured endpoints, with bounded retry budgets.

## How the services communicate

- PostgreSQL is the integration point between services.
- Prediction hands work to trading through `predictions_outbox`.
- No external message queue is needed, for the current service shape or for
  the decision-funnel scaffold.
- Observability is separate from business flow. Metrics and health endpoints
  should degrade safely when Prometheus or Grafana are unavailable, and
  observability must not block the primary service loops. `METRICS_ENABLED=false` disables
  live metric registration, updates and exposition without changing business
  or runtime paths.

## Runtime flow

1. The RPC pipeline discovers and tracks pools, enriches them, and persists
   snapshots and derived windows.
2. The prediction service runs independently of `TRADING_ENABLED`. Under
   explicit `decision_funnel_v1` activation, it verifies the manifest and
   writes terminal funnel outcomes to `predictions_outbox`.
3. With `TRADING_ENABLED=true`, trading claims only trading-claimable
   predictions, evaluates the scam-gate predicate layer (ADR-165; serving
   off by default, evidence writing always on), rejects anything outside the
   live singleton-buy boundary, and, with `TRADING_DRY_RUN=false`, executes
   approved trades.
4. Direct-swap execution routes through the AMM-specific builder under
   `helios/trading/direct_swap/builders/`. Pumpswap pools support the
   cashback claim path per ADR-167.
5. Position monitoring drives direct `4x + 6h timeout` exits.

The legacy Solscan runner is no longer in the code. `helios.orchestrator.rpc_main`
exits unless `PIPELINE_PROVIDER=helius`, which is the default.

## Deployment

> **In this distribution:** `deploy/` is not included. This section records how the private deployment ran; its commands cannot run from this checkout as written.

Render was the target platform for the tracked deployment shape.

| Render service | Type | Start command or contents | Metrics port |
| :-- | :-- | :-- | :-- |
| `helios-pipeline` | private service | `python -m helios.orchestrator.rpc_main` | `9002` |
| `helios-prediction` | private service | `python -m helios.prediction.main` | `9001` |
| `helios-trading` | private service | `python -m helios.trading.main`; activation stays blocked until the deployment and runbook proof is complete | `9000` |
| `helios-prometheus` | private service | repo-owned scrape config under `deploy/observability/prometheus/`; persistent disk-backed TSDB under `/var/data` | — |
| `helios-grafana` | web service | repo-owned provisioning under `deploy/observability/grafana/`; operator dashboards and baseline alerts | — |
| `helios-dashboard` | web service | repo-owned Rust crate and Docker packaging under `deploy/observability/dashboard/`; a lightweight companion for fast service-health, pipeline, trading and connectivity checks | — |

### Local smoke topology

- `deploy/docker-compose.yml` is the phase-1 observability smoke stack. The
  default compose file contains only `helios-prometheus` and
  `helios-grafana`. It deliberately leaves out `postgres`, `migrations` and
  the Helios app services, so it consumes neither `DATABASE_URL` nor optional
  app env for business services.
- `helios-dashboard` is validated separately, through its own crate tests and
  a repo-root Docker build. It is deliberately left out of the default
  compose smoke.
- `deploy/docker-compose.helios-stack.yml` plus `--profile helios-stack` is
  the separate, opt-in local Helios runtime path. It mirrors the Render
  discovery hostnames with Compose network aliases.
- The smoke stack is meant to validate Prometheus config rendering; Grafana datasource,
  dashboard and alert provisioning; and dashboard loading without manual
  datasource edits.

## Observability

Observability is split on purpose: `helios-dashboard` gives fast,
glanceable checks from a phone or browser, and Grafana holds the deeper
dashboards, history and alert-oriented investigation.

### Metrics

Each long-running service exposes Prometheus metrics through a small FastAPI
metrics server.

`METRICS_ENABLED=true` is the normal live posture. With
`METRICS_ENABLED=false`, live-service metrics listeners stay bound and return
the disabled exposition body `# metrics disabled\n`, live registry
generation is skipped, and metric writes go through no-op primitives.
Historical backfill has no HTTP exporter, but its `backfill` metrics
namespace uses the same enabled/disabled factory seam.

| Service | Metrics |
| :-- | :-- |
| RPC pipeline | `helios_rpc_cycle_duration_seconds`, `helios_rpc_snapshots_success_total`, `helios_rpc_snapshot_errors_total{reason}`, `helios_rpc_slot_lag`, `helios_rpc_monitored_pools`, plus supporting stage and RPC/WebSocket metrics |
| Prediction | `helios_prediction_frontier_predictions_total`, `helios_prediction_exit_predictions_total`, `helios_prediction_errors_total{type}`, `helios_prediction_latency_seconds{kind}` |
| Trading | `helios_trading_buys_executed_total`, `helios_trading_sells_executed_total`, `helios_trading_executor_errors_total{type}`, `helios_trading_critical_errors_total{type}`, plus bankroll, inventory and liquidity-gate gauges and counters |

### Health endpoints

The phase-1 `/health` endpoints are deliberately minimal and cheap.

| When | HTTP status | Body |
| :-- | :-- | :-- |
| Before the metrics HTTP server finishes its own setup | `503` | `status: starting`, `reason: metrics_http_server_not_initialized` |
| After setup | `200` | `service`, `initialized`, `metrics_enabled`, `metrics_port` |

They are shallow checks: they do not probe or orchestrate DB, RPC or
worker-loop readiness.

### Operator surfaces

- **Grafana.** Dashboard `Helios Overview`: target availability; pipeline
  cycles and snapshots; RPC cycle duration, slot lag and monitored pools.
  Dashboard `Helios Service Activity`: prediction activity and errors;
  trading activity and errors.
- **helios-dashboard.** A Basic-auth Axum proxy over private Prometheus,
  with curated metrics for service health, pipeline activity, trading
  posture and connectivity. It serves self-hosted IBM Plex Mono assets and a
  single responsive HTML page for phone or browser use.
- **Alerts.** Rules: scrape target down; RPC pipeline stalled. Routing: one
  placeholder/default receiver, with no routing tree in phase 1.

For the operator procedure and verification steps, see the
[Phase 1 Observability Stack Runbook](../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md).

### Model Observatory

The Model Observatory is a local research and inspection surface for ML Lab
artifacts, not a deployed production service. Its code also lives under
`deploy/`.

- Service code: `deploy/observability/observatory/`
- Frontend: static vanilla JS served by the same FastAPI app
- Data source: read-only filesystem access to `dev/ml_lab` run, prediction,
  label and feature-frame artifacts
- Local URL: `http://127.0.0.1:8710/`
- Start command:
  `.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710`
- Views: scorecard, confusion matrix, conformal metrics, threshold economics
  and PnL estimation, pool drill-down, run comparison

For startup and smoke checks, see the
[Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md).

## ML Lab research plane

`dev/ml_lab/` is the offline research, training and evaluation control
plane. It is a peer of the runtime services in scope, but they never import
it. The seam between them is frozen artifacts, registry entries, metadata
sidecars, replay contracts, label views, target matrices, package evidence
and model bundles.

Runtime services consume the `model_registry` entries and replay contracts
that ML Lab produces. ML Lab reads runtime artifacts (windows, timeseries,
pool labels) read-only through the prod-dense source bundle. There is no live
network or shared state between them.

### Layout

- `dev/ml_lab/lib/` — the research library: pipeline executor, stages,
  sweeps, ensembles, calibration/conformal, relational/FAISS retrieval,
  labeling, target builders, evaluators, comparison, sidecar
  materialization, sidecar package validation and temporal split proof.
- `dev/ml_lab/scripts/` — the canonical CLI seams: `freeze_dataset`,
  `export_prod_dense_15s`, `validate_dense_activity_contract`,
  `materialize_dense_grid`, `materialize_target_matrix`,
  `import_label_source`, `materialize_label_view`, `build_review_queue`,
  `make_pool_splits`, `build_feature_frame`, `materialize_sidecar`,
  `validate_sidecar_package`, `run_pipeline`, `run_sweep`, `compare_runs`,
  `validate_specs`.
- `dev/ml_lab/specs/`, `spec_sources/` and `registry/` — the immutable
  declarative inputs: datasets, target recipes, label sources, label views,
  splits, features, pipelines, sweeps, ensembles, decisions, evaluators,
  replay contracts, filtered universes, sidecar recipes, semantic contracts
  and decision stacks. `registry/` is not included in this distribution.

### Components

- **Pipeline executor.** A composable DAG built from `PredictionStageSpec`,
  `EnsembleStageSpec`, `DecisionStageSpec`, `StageEvaluatorSpec` and
  `PipelineEvaluatorSpec`. Artifact reuse is keyed by semantic fingerprint,
  so unchanged upstream stages skip recomputation. Manifests record
  preprocessing provenance, source-data fingerprints and partition-safety
  metadata for audit.
- **Training policies.** `full_fit | oof_kfold` with `group_key`,
  `n_splits`, `stratify_field` and an optional `final_refit`. Sample
  weighting: `none | balanced_binary | column_value | balanced_binary_x_column_value`.
- **Sweeps and research families.** `run_sweep.py` runs a `base_pipeline`
  against a list of `variants` (each with arbitrary override keys), with an
  optional `comparison_baseline` against a named benchmark or an explicit
  run_id. Research families bind cutoff_minutes, target recipes, split
  profiles, feature profiles (with aggregation windows) and label views; the
  cutoff is templated through the `{cutoff}` token.
- **Ensembles.** `weighted_score` (normalized weight dict), `rank_average`,
  or `vote` (with an optional `minimum_votes` quorum). Heads must be
  compatible (same row set); ensemble inputs are explicit `HeadRef`
  (`stage_id` + `head_id`) lists.
- **Calibration and conformal.** Platt calibration with split-safe slices;
  degenerate single-class slices fall back to a constant calibrator.
  Split-conformal sets with an `alpha` selector and the
  `ceil((n+1)(1−α))/n` quantile rule; output flows through `aux_payload`
  JSON merged into predictions.
- **Relational / FAISS retrieval.** Fit-time-only neighbour features. FAISS:
  backend (`flat | ivf`), distance metric (`l2 | cosine`), input scaling
  (`none | zscore`), k, `self_exclusion`. KMeans: n_clusters, init, n_init,
  max_iter, scaling. Fitted state is immutable and tagged with
  `relational_state_fingerprint`; sidecars persist per transform.
- **Decision boundaries.** `threshold | top_k | budget | rule (deferred)`.
- **Evaluation.** AP, ROC-AUC, log_loss, top-k precision (auto-scaled
  `k = ceil(√n)`), F1, confusion. `compare.py` benchmarks against named
  registry entries or explicit run_ids; reports embed dataset-prevalence
  notes so that an enriched dataset is never read as live prevalence.
- **Dataset bundles.** `LocalBackfillSourceBundleSpec` (membership oracle
  plus raw windows/timeseries) for the historical backfill path;
  `ProdDbDense15sSourceBundleSpec` for read-only prod DB pulls. Prod-dense
  exports mandate closed `volume_windows_15s` for activity and
  `pool_timeseries` as as-of state, with `pt_*_snapshot` audit-column
  renaming. Source-contract validation runs separately from materialization.
- **Labeling.** Target matrices are materialized from windows plus pool
  timeseries (with 15s aliasing); imported CSV/TXT label sources are tracked
  by SHA-256; label views combine them, with parquet-shape validation at
  write time. `manual_override_sources` fails closed until implemented.
- **Target recipes.** The `r_realizable_custom` family, parameterized by
  cutoff, persistence rule, price columns and liquidity thresholds, written
  to export-scoped target matrices.
- **Replay contracts and filtered universes.** `specs/replay_contracts/` are
  no-training source-artifact replay controls; they are no promotion
  evidence. `specs/filtered_universes/` defines immutable tradeable-universe
  siblings with explicit denominator and fingerprint disclosure.
- **Semantic sidecar packages.** `specs/sidecar_recipes/`,
  `specs/semantic_contracts/` and `specs/decision_stacks/` separate
  mechanical sidecar replayability from semantic permission and funnel
  routing. Recipes declare algorithm, input and output mechanics; sidecar
  state and frame manifests bind the learned-state lifecycle and target-blind
  materialization; semantic contracts declare component role,
  packageability, feature-time class and decision power; decision stacks
  declare routing, terminal reason columns and denominator reconciliation.
  `materialize_sidecar.py` creates sidecar state and frame manifests;
  `validate_sidecar_package.py` proves lifecycle, target-blind audits,
  fit/score disjointness, route evidence, terminal reasons and denominator
  reconciliation before feature-frame consumption. A sidecar can feed feature
  frames only after this validation proves the mechanical and semantic
  package.
- **Split evidence.** Seeded splits remain `seeded_holdout`. Temporal claims
  require `chronological_cut` manifests with `temporal_holdout` evidence from
  frozen raw `pool_metadata.created_time`, fixed UTC boundaries, fail-closed
  timestamp handling and target-free assignment proof.
- **Inspection.** The [Model Observatory](#model-observatory) reads ML Lab
  outputs (run manifests, predictions, labels, feature frames) for visual
  review, threshold economics and run comparison.

For working rules and the canonical command chain, see the
[ML Lab README](../../dev/ml_lab/README.md),
[ML Lab Context](../../dev/ml_lab/CONTEXT.md) and
[ML Lab Research Control Plane](../knowledge/research_backfill_and_validation/ml-lab-control-plane_4e56fe4b26e51c70.md).

## Configuration

All runtime configuration flows through `helios/config.py`.

### Observability

| Setting | Meaning |
| :-- | :-- |
| `METRICS_ENABLED` | `true` for normal live Prometheus registration and exposition; `false` for no-op metric registration and updates, plus disabled `/metrics` exposition where an HTTP metrics server exists |
| `METRICS_HTTP_HOST`, `METRICS_HTTP_PORT` | shared metrics server host and default port |
| `TRADING_METRICS_HTTP_PORT`, `PREDICTION_METRICS_HTTP_PORT`, `RPC_METRICS_HTTP_PORT` | optional per-service port overrides |

### Live path

| Setting | Meaning |
| :-- | :-- |
| `PIPELINE_PROVIDER=helius` | the Helius/RPC pipeline |
| `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1` | selects the new scaffold when an activation pass explicitly configures it; the code default is `legacy_prediction_set`, and `frozen_t2_binary` is a staged family |
| `PREDICTION_FUNNEL_ARTIFACT_NAME=decision_funnel_v1_manifest` | the funnel manifest artifact |
| `FRONTIER_USE_FAISS=false` | remains the setting for the legacy XGB lineage; `decision_funnel_v1` uses manifest/model/sidecar verification instead of FAISS |
| `FRONTIER_RUNTIME_METADATA_PATH` | JSON metadata sidecar for the Frozen T2 family (`model_id`, `cutoff_minutes`, `feature_cols`, named production thresholds, `production_max_hold_minutes`) |
| `ENABLE_EXIT_MODEL_PREDICTIONS=false` | for `decision_funnel_v1` |
| `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false` | |
| `S1_TARGET_MULTIPLE=4.0`, `S1_MAX_HOLD_HOURS=6` | legacy XGB defaults; the final decision-funnel route-exit values are still open |
| `SWAP_PROVIDER=direct` | the production hot path; Jupiter is the fallback per ADR-163 |

### Scam gate (ADR-165)

| Setting | Meaning |
| :-- | :-- |
| `SCAM_GATE_ENABLED=false` | the serving default; set `true` only after the active blacklist version has been validated on live evidence |
| `SCAM_GATE_ACTIVE_BLACKLIST_VERSION` | the blacklist version the serving layer consumes |
| `SCAM_GATE_ENABLE_BLACKLIST_CREATOR`, `SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL`, `SCAM_GATE_ENABLE_SAME_SLOT_WHALE`, `SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED` | per-rule kill switches |
| `SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO`, `SCAM_GATE_SUPPLY_EVIDENCE_RATIO`, `SCAM_GATE_SAME_SLOT_WINDOW_SLOTS`, `SCAM_GATE_SAME_SLOT_WHALE_USD`, `SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS`, `SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD`, `SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON` | per-rule thresholds, shared between the serving and async-evidence paths |

## References

- [Project Helios README](../../README.md)
- [Engineering Primer](536ea7cf2baf447f_engineering_primer.md)
- [Decision Funnel V1 Current Posture](../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md)
- [Render Tiny-Live Deployment Plan](../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)
- [Phase 1 Observability Stack Runbook](../runbooks/cafefb74ec1cad32_phase1_observability_stack_runbook.md)
- [Model Observatory Local Runbook](../runbooks/e08668c62ddb1bd5_model_observatory_local_runbook.md)
- [Prometheus Metrics KB](../knowledge/observability_and_operations/prometheus_metrics_85cc54d2832a496a.md)
