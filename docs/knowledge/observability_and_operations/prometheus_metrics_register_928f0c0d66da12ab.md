---
id: 928f0c0d66da12ab
alias: "myth journey addict soap patrol few"
kind: kb
title: "Prometheus Metrics Register and Gap Snapshot"
created: 2026-04-28
updated: 2026-12-01
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
summary: "Source-backed register of current Helios Prometheus exposition, metric honesty, observability-boundary risks, and missing coverage."
tags: [prometheus, metrics, observability, register]
projects: [project_helios]
code_paths:
  - helios/monitoring/
links:
  - rel: see_also
    id: 85cc54d2832a496a
    note: "Prometheus metrics patterns and wiring KB"
---

# Prometheus metrics register

This register records, from source, which Prometheus metrics Helios
exposes, whether each family works and measures what its name says, whether
a metric failure is isolated from runtime behavior, and which coverage is
missing. It is a snapshot as of 2026-04-28, refreshed after the 2026-04-28
Prometheus observability-boundary cleanup commits. It favors code anchors
over historical intent; when it conflicts with older Prometheus notes, treat
this register as the newer snapshot. Every metric addition, deletion or
rename should update it.

> **In this distribution:** `deploy/` is not included.

## Reading the tables

| Field | Meaning |
|---|---|
| Exposure | `live scrape`: emitted from a service `/metrics`; `process-local`: registered in a process, but that entrypoint starts no exporter; `optional`: works only if a caller injects a metrics adapter. |
| Works | Whether the metric family is created and updated on the current source path. `Partial` usually means creation works but update coverage or serving is incomplete. |
| Honesty | Whether the metric name, help text, labels and update sites match what the series actually measures. Some metrics still work but are not fully honest; dashboards should avoid treating them literally until names, labels or update semantics are corrected. |
| Boundary | Whether metric failure is isolated from primary runtime behavior. Anything marked `risk` should be fixed with best-effort wrappers or a narrow, documented fail-closed safety gate. |

The gap tables suggest future metrics. Unless a row says otherwise, keep
their updates best-effort and downstream of the primary decision or
persistence, and keep label sets bounded, with no per-pool labels.

## Export and scrape wiring

The central metrics seam is mostly healthy. `METRICS_ENABLED=false` keeps
live service `/metrics` routes reachable, returns `# metrics disabled\n`, and
routes metric handles through no-op primitives instead of requiring business
code to branch on the flag.

| Surface | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---:|---:|---:|---|---|
| Shared factory and disabled seam | all services | Yes | Yes | OK | `helios/monitoring/metrics_base.py` (`MetricsFactory`, `init_metrics`, `render_metrics_response`) | `MetricsFactory._pref` adds `helios_<service>_` unless the name already starts with `helios_`; disabled factories return no-op counters/gauges/histograms. |
| Shared `/metrics` renderer | trading, prediction, RPC | Yes | Yes | OK | `helios/monitoring/metrics_base.py` (`render_metrics_response`) | Disabled mode returns `# metrics disabled\n` without calling `generate_latest`. Enabled generation failures return an error exposition response rather than raising into the app. |
| Trading exporter | live scrape | Yes | Yes | OK | `helios/trading/main.py` (`TradingService.initialize`) | Creates `TradingMetricsManager`, initializes shared `rpc`, `jito` and `direct_swap` factories, then starts the HTTP server. Startup exceptions around the HTTP server are logged and absorbed. |
| Prediction exporter | live scrape | Yes | Partial | OK | `helios/prediction/main.py` (`_main_async`) | Exporter wiring works; several prediction metric labels/counters are semantically loose. Constructor failures outside the central factory would still abort startup. |
| RPC pipeline exporter | live scrape | Yes | Partial | OK | `helios/orchestrator/rpc_main.py` (`_amain`); `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`) | Starts `/metrics`, initializes the `rpc`, `token_age` and `sol_usd_oracle` namespaces with the runtime enabled mode, and attaches WS/shared-transaction metrics and, through `DbCore`, the DAL counters. |
| Prometheus scrape config | deployment template | Yes | Yes | OK | `deploy/observability/prometheus/prometheus.yml.tmpl` | Three DNS-based jobs in the stack template: `helios-pipeline:9002`, `helios-prediction:9001`, `helios-trading:9000`. |
| Backfill metrics | process-local | Partial | Mostly | OK for metric writes; exposure deferred | `helios/backfill/main.py` (`main`); `helios/backfill/orchestrator.py` (`BackfillOrchestrator.__init__`, `BackfillOrchestrator._inc_metric`) | Registered under `backfill`; the CLI starts no HTTP exporter, so operators should not expect live Prometheus series from normal backfill CLI runs. The metrics can still serve tests or future push/export modes. |
| Validation harness backfill metrics | process-local | Partial | Mostly | Follows backfill | `helios/validation/harness.py` (`ValidationHarness._run_backfill`) | Validation can pass `METRICS_ENABLED` into backfill runs, but creates no scrape endpoint. |
| DAL/reaper optional metrics | RPC live scrape | Partial | Partial | Mostly OK | `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`); `helios/database/pipeline.py` (`PipelineDataAccess.__init__`); `helios/database/reaper.py` (`ReaperDataAccess._metrics_adapter`) | Work only if `core._metrics` is set. The RPC orchestrator attaches its `rpc` factory to `DbCore`. Both DALs read `core._metrics` when they emit, so the pipeline DAL counters and the reaper metrics emit there. Other processes attach no factory. |

## Boundary risks

The register first identified three non-backfill runtime risks and one
backfill risk. The code cleanup resolved the metric-write boundary hazards.
Backfill exposure remains deliberately out of scope.

| Status | Risk | Current behavior | Evidence / remaining work |
|---|---|---|---|
| Fixed | Trading stable-floor gauges inside rebalance | `_update_floor_gauges()` catches per-mint label/set failures and logs through `_log_best_effort`; `_check_and_rebalance()` continues to plan selection and maintenance swap execution. A metric label/set failure should not force maintenance failure backoff. | Source: `helios/trading/worker.py` (`TradingWorker._update_floor_gauges`, `TradingWorker._check_and_rebalance`); regression tests in `tests/trading/test_worker.py`. |
| Fixed | WebSocket heartbeat message-age metric write | `msg_age` is computed before the metric write; only `g_time_since_last_message_seconds.set(...)` is behind `_metrics_call`. Metric failure should not mask heartbeat timeout. | Source: `helios/providers/ws_client.py` (`WsClient._heartbeat_loop`). |
| Fixed | WebSocket heartbeat pong metric write | Successful ping/pong control flow updates `_last_pong_ts`; only the pong-age metric write is behind `_metrics_call`. Metric failure should not trigger reconnect or heartbeat failure handling. | Source: `helios/providers/ws_client.py` (`WsClient._heartbeat_loop`). |
| Fixed for metric writes; exposure still deferred | Backfill metric writes in pool processing | Counter increments and histogram observations go through the `_inc_metric()` / `_observe_metric()` helpers, so Prometheus failures should not change pool processing outcomes. CLI runs still give operators no normal live scrape endpoint. | Source: `helios/backfill/orchestrator.py` (`BackfillOrchestrator._inc_metric`, `_observe_metric`, and their callers in `_process_row` and `_persist`). |
| Watch | Metrics HTTP server late bind/listen failures | Service startup awaits setup helpers that schedule Uvicorn server tasks; bind failures after task creation may leave `/metrics` unavailable while the service continues. This is an operator visibility risk, not a business-logic crash. | Consider a startup readiness confirmation for the exporter task if scrape availability becomes a rollout gate. |

## Trading

Exposed through the trading `/metrics` process when `METRICS_ENABLED=true`.
Exposure is `live scrape` unless the notes say otherwise.

| Family or names | Type | Labels | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---:|---:|---:|---|---|
| `helios_trading_buys_executed_total`, `sells_executed_total`, `trades_in_profit_total`, `trades_in_loss_total` | Counter | none | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`); `helios/trading/logger.py` (`ExecutedTradesLogger.log_buy`, `ExecutedTradesLogger.log_sell`) | Core durable trade outcome counters. |
| `helios_trading_executor_errors_total`, `critical_errors_total` | Counter | `type` | Yes | Mostly | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | Manager methods normalize error types; useful, but not a full exception taxonomy. |
| `helios_trading_sniffer_events_total` | Counter | `event` | Partial | Partial | OK | `helios/trading/metrics.py` (`TradingMetricsManager`); `helios/trading/entry/screening.py` (`TradeScreener.check_token_security`) | Counts in-house token safety check events; the metric name keeps the old `sniffer` prefix. Some events, such as bypass/cache-hit, have no obvious live call sites. |
| `helios_trading_circuit_events_total` | Counter | `service`, `event` | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | Circuit-breaker event family. |
| `helios_trading_positions_recovered_total`, `recovery_outcome_total` | Counter | stage/result on outcome | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | Recovery is visible, but not every manual-required state has a Prom gauge. |
| `helios_trading_low_liquidity_confident_buy_candidates_total`, `entry_liquidity_gate_skips_total` | Counter | none | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | Good coverage for the canonical entry-liquidity floor. |
| `helios_trading_trade_skip_total`, `rebalance_skip_total`, `rebalance_triggered_total`, `maintenance_swap_total`, `system_halt_total` | Counter | bounded reason/direction/result labels | Yes | Mostly | OK | `helios/trading/metrics.py` (`TradingMetricsManager`); `helios/trading/worker.py` (`TradingWorker._check_and_rebalance`) | Rebalance-triggered metric writes are guarded; adjacent stable-floor gauge writes are best-effort. |
| `helios_trading_sol_usd_unavailable_total` | Counter | none | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`); `helios/trading/price_oracle.py` (`PriceOracle._record_unavailable_metric`) | Trading-side lookup misses against the canary price reader. |
| `helios_trading_wallet_capital_mismatch_skip_total`, `reservation_revalidation_reject_total`, `boost_flag_write_failed_total` | Counter | bounded reason labels where present | Yes | Mostly | Watch | `helios/trading/metrics.py` (`TradingMetricsManager`) | `increment_wallet_capital_mismatch_skip()` also updates manager state consumed by drift detection; that state is not purely observability. |
| Bankroll and live-buy capital gauges | Gauge | some one-hot labels | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | Ledger/wallet spendable capital, drift, reconciliation health, pending reservations/intents, deployable capital and capital source. |
| Inventory gauges | Gauge | none | Partial | Partial | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | `inventory_nav_usd` is useful, but can stay stale when SOL/USD valuation is unavailable. |
| Portfolio valuation gauges | Gauge | none | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`) | The current OPEN position count is `helios_trading_portfolio_open_positions_count`; related priced/unpriced gauges describe the latest valuation pass. |
| Entry and operational-floor gauges | Gauge | `mint` for floor ratio/breach | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager`); `helios/trading/worker.py` (`TradingWorker._update_floor_gauges`) | Definition is fine; the update path is isolated with per-mint best-effort handling. |
| `helios_trading_executor_latency_seconds` | Histogram | `op` | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager.h_executor_latency`) | Executor operation latency. |
| `helios_trading_realized_pnl_usd` | Gauge | none | Yes | Yes | OK | `helios/trading/metrics.py` (`TradingMetricsManager.g_realized_pnl`) | Current cumulative realized PnL can decrease, so it is correctly a gauge without a `_total` suffix. |
| `helios_direct_swap_attempts_total`, `success_total`, `failures_total`, `latency_seconds` | Counters/histogram | `amm_type`, `direction`, `reason`, `phase` | Yes | Yes | OK | `helios/trading/direct_swap/monitoring.py` (`c_direct_swap_attempts` and siblings) | Live scrape in trading when touched. Update helpers are best-effort. |
| `helios_jito_submissions_total`, `tip_percentile_used_total`, `circuit_breaker_trips_total`, `fallback_total`, `circuit_breaker_state`, `tip_lamports`, `submission_duration_seconds` | Counters/gauge/histograms | bounded status/reason/percentile labels | Yes | Yes | OK | `helios/trading/jito/metrics.py` (`c_jito_submissions_total` and siblings) | Live scrape in trading when touched. Lazy definitions use the `jito` namespace after trading initializes the factory. |

Trading gaps:

| Gap | Why useful | Suggested shape and guardrail |
|---|---|---|
| Entry worker funnel | Shows where candidates disappear before trade intent creation. | Counters for eligible outbox rows, claimed rows, stale prediction rejects, no-buy, no liquidity, cooldown and successful durable intents. |
| Outbox backlog and age | Shows whether prediction output is piling up. | Gauges for eligible backlog and oldest eligible row age, from a read-only DB snapshot; failures should not block trading. |
| Position lifecycle gauges | Recovery and manual reconciliation need glanceable counts. | Gauges by status: open, pending exit, manual required, ambiguous send, pending reservations, unreconciled intents. |
| Fill quality economics | Current counters do not explain slippage or quote-vs-settled quality. | Histograms for realized slippage, fees, quote latency, fill latency and exit reason outcomes, instrumented after durable state is written. |
| Oracle freshness in trading | `sol_usd_unavailable_total` is useful but not enough for dashboards. | Gauge for the trading oracle's last-success timestamp/source/degraded state. Metric failure must not affect the price-read outcome. |

## Prediction and scam gate

Exposed through the prediction `/metrics` process when
`METRICS_ENABLED=true`; every family below is `live scrape`.

| Family or names | Type | Labels | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---:|---:|---:|---|---|
| `helios_prediction_frontier_predictions_total` | Counter | none | Yes | Yes | OK | `helios/prediction/metrics.py` (`PredictionMetricsManager`); `helios/prediction/workers.py` (`FrontierPredictionWorker._process_batch`) | Increments after a successful frontier insert. |
| `helios_prediction_exit_predictions_total` | Counter | none | Yes | Partial | OK | `helios/prediction/metrics.py` (`PredictionMetricsManager`); `helios/prediction/workers.py` (`ExitPredictionWorker._process_batch`) | Counts normal updates, already-updated-by-another-worker races and self-heal insert paths, so it is not strictly "produced by this worker." |
| `helios_prediction_errors_total` | Counter | `type` | Yes | Partial | OK | `helios/prediction/metrics.py` (`PredictionMetricsManager.increment_prediction_errors`); `helios/prediction/workers.py` (`FrontierPredictionWorker._process_batch`, `ExitPredictionWorker._process_batch`) | The allow-list collapses `frontier_missing_creation_time`, `frontier_batch` and `exit_missing_creation_time` into `unexpected`. |
| `helios_prediction_latency_seconds` | Histogram | `kind` | Yes | Misleading for exit | OK | `helios/prediction/metrics.py` (`PredictionMetricsManager.record_prediction_latency`); `helios/prediction/workers.py` (`FrontierPredictionWorker._process_batch`, `ExitPredictionWorker._process_batch`) | The exit worker calls `record_prediction_latency()` without `kind="exit"`, so exit latency is emitted as `kind="frontier"`. Error paths generally record no latency. |
| `helios_prediction_decision_funnel_topology_components` | Gauge | `runtime_family`, `component` | Yes | Yes, scoped | OK | `helios/prediction/metrics.py`; `helios/prediction/main.py`; `helios/prediction/funnel/activation.py` | Set after `decision_funnel_v1` activation verification. `component` is a closed set of topology-count buckets; it exposes no model ids, route ids, artifact versions, checksums, pool addresses or sidecar package versions. |
| `helios_prediction_scam_gate_rule_hits_total` | Counter | `rule`, `surface` | Yes | Yes | OK | `helios/scam_gate/observability.py` (`ScamGateObservability.observe_rule_hits`) | Serving-path rule-hit visibility. |
| `helios_prediction_scam_gate_pass_total` | Counter | `surface` | Yes | Yes | OK | `helios/scam_gate/observability.py` (`ScamGateObservability.observe_serving_snapshot`, `ScamGateObservability.observe_passes`) | Counts clean returned candidates only; fail-open missing-discovery rows do not count as passes. |
| `helios_prediction_scam_gate_missing_discovery_skip_total` | Counter | `surface` | Yes | Yes | OK | `helios/scam_gate/observability.py` (`ScamGateObservability.observe_missing_discovery_skip`) | Serving rows that fail open because discovery data is missing. |
| `helios_prediction_scam_gate_active_blacklist_size` | Gauge | none | Yes | Yes, scoped | OK | `helios/scam_gate/observability.py` (`ScamGateObservability.set_active_blacklist_size`); `helios/database/prediction.py` (`PredictionDataAccess._refresh_active_blacklist_size`) | Honest for the prediction-serving context only. RPC-side scam-gate surfaces intentionally do not expose this gauge. |

Prediction and scam-gate gaps:

| Gap | Why useful | Suggested shape and guardrail |
|---|---|---|
| Prediction evaluation volume | Current counters show inserted predictions, not all evaluated candidates. | `helios_prediction_evaluations_total{model, outcome}` with bounded model/outcome labels. Increment after the model call returns; absorb failures. |
| Buy-signal and prediction-set output | Shows whether the model is producing actionable `[1]` outputs. | Counters for `prediction_set` class, buy signal, no-buy and confidence bucket. |
| Candidate rejection/drop reasons | Explains why frontier candidates do not become outbox rows. | Counter family by bounded reason. |
| Frontier/exit backlog age | Detects worker starvation or DB/query drift. | Gauges for backlog count and oldest candidate age per worker. Read-only query failures should not affect workers. |
| Scam-gate evaluated/blocked totals | Current pass and rule-hit counters are useful but do not directly expose total evaluated/blocked. | `scam_gate_evaluations_total{surface}` and `scam_gate_blocked_total{surface, rule}`. Keep the current logging/metrics failure isolation in `ScamGateObservability`. |
| Runtime/model identity | Dashboard panels need to identify the active model/runtime bundle. | Info-style gauge with low-cardinality labels, or a textfile-style deployment annotation. Do not include dynamic paths or checksums if label churn becomes cardinality noise. |

## RPC pipeline, providers, oracle and token age

RPC, WebSocket, token-age and SOL/USD oracle metrics are exposed through the
RPC pipeline `/metrics` process once the relevant lazy handles have been
touched. Exposure is `live scrape` unless the notes say otherwise.

| Family or names | Type | Labels | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---:|---:|---:|---|---|
| RPC namespace initialization | factory setup | none | Yes | Yes | OK | `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`) | Initializes the `rpc`, `token_age` and `sol_usd_oracle` factories with the runtime enabled mode. |
| `helios_rpc_stage_duration_seconds`, `stage_errors_total`, `cycle_duration_seconds` | Histograms/counter | stage/type labels where present | Yes | Yes | OK | `helios/orchestrator/pipeline/cycle_pipeline.py` (`CyclePipeline._ensure_metrics`) | Stage wrapper metrics are explicitly best-effort. |
| `helios_rpc_discovery_events_total`, `discovery_queue_size` | Counter/gauge | `program` on events | Yes | Mostly | OK | `helios/orchestrator/pipeline/stages/discovery_stage.py` (`DiscoveryStage.__init__`) | In normal operation the supported discovery programs bound the `program` label. |
| `helios_rpc_enhanced_discovery_events_total`, `enhanced_discovery_last_event_timestamp_seconds`, `enhanced_discovery_queue_size` | Counter/gauges | `program`, `stage` | Yes | Mostly | OK | `helios/collectors/pool_discovery_enhanced.py` (`EnhancedPoolDiscoveryCollector.__init__`) | Stages are bounded (`matched`, `parsed`, `valid`, `persisted`). `matched` means an init marker matched for a specific program, not raw WS log intake. Runtime health enforces per-program raw-log freshness internally and logs `ENHANCED_DISCOVERY_UNHEALTHY`; while matched init events continue, dashboards should use `program`-scoped `stage="persisted"` freshness. |
| `helios_rpc_skipped_snapshots_total` | Counter | `status` | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/filter_stage.py` (`FilterStage.__init__`) | Counts sampling skips, not decode/persist skips. |
| `helios_rpc_snapshot_errors_total`, `decimals_unknown_total`, `decode_*`, `decode_latency_seconds` | Counters/histogram | reason/component/program/decoder labels | Yes | Mostly | OK | `helios/orchestrator/pipeline/stages/snapshot_stage.py` (`SnapshotStage.__init__`) | `program` is acceptable if sourced from bounded AMM program IDs; arbitrary DB values would become a cardinality risk. |
| `helios_rpc_snapshots_success_total`, `snapshot_errors_total` from persistence | Counter | reason on errors | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/persistence_stage.py` (`PersistenceStage.__init__`) | Success means persisted snapshot rows/batches, not merely computed snapshots. |
| `helios_rpc_slot_lag` | Gauge | none | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/sync_stage.py` (`SyncStateStage.__init__`) | Processed vs finalized slot lag. |
| `helios_rpc_monitored_pools` | Gauge | none | Yes | Partial | OK | `helios/orchestrator/pipeline/stages/tx_drain_stage.py` (`TxDrainStage.__init__`) | Pools monitored by the transaction counter, not total DB pools fetched. |
| `helios_rpc_request_latency_seconds` | Histogram | `method` | Partial | Partial | OK | `helios/monitoring/metrics_rpc.py` (`rpc_latency`); `helios/providers/rpc_client.py` (`RpcClient._rpc`) | Live scrape in processes using `RpcClient`. Useful central latency, but retry/status/error counts remain mostly internal, and not every failure exit is latency-observed. |
| WebSocket connection/subscription/mux/callback metrics | Gauges/counters/histogram | bounded status/source/shard labels | Yes | Mostly | OK | `helios/monitoring/metrics_ws.py` (`WebSocketMetrics`) | Broad and useful definitions; heartbeat age/pong writes are isolated from timeout/reconnect control flow. |
| `helios_rpc_ws_connection_state` | Gauge | `state` | Yes | Yes | OK | `helios/monitoring/metrics_ws.py` (`WebSocketMetrics.g_connection_state`, `WebSocketMetrics.set_state`) | Labeled one-hot gauge for `connecting`, `connected`, `reconnecting` and `disconnected`; unknown states map to `disconnected`. |
| `helios_rpc_ws_reconnect_attempts_total` | Counter | `attempt_number` | Yes | Yes but cardinality watch | OK | `helios/monitoring/metrics_ws.py` (`WebSocketMetrics.c_reconnect_attempts_total`) | The attempt-number label can grow over a long-lived process. |
| Shared getTransaction metrics | Counters/gauges | none | Yes | Yes | OK | `helios/monitoring/metrics_get_transaction.py` (`SharedGetTransactionMetrics`); `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`) | Cache hits, coalesced waits, misses, retries, errors, inflight requests and cache entries. No latency or failure-reason detail. |
| Token-age metrics | Counters/gauge/histogram | classification/source/decision labels | Yes | Mostly | OK | `helios/monitoring/metrics_token_age.py` (`token_age_verification_duration` and siblings) | Good coverage for verification, classification, cap hits, blocktime source, decisions, gating state and risk-diff counts. Cached/TTL short-circuits are not fully represented. |
| SOL/USD oracle metrics | Gauges/counters | confidence/pool/reason labels | Yes | Mostly | OK | `helios/monitoring/metrics_oracle.py` (`sol_usd_oracle_price` and siblings) | Price/timestamp are the "last accepted result"; operators must use timestamp age to detect staleness. |
| Volume collector pricing/reserve-source metrics | Counters | component/status/source/vault-source labels | Yes | Mostly | OK | `helios/collectors/volume_collector.py` (`VolumeCollector.__init__`) | Live scrape when the side collector is enabled. Pricing decision/volume counters and reserve-source counters under the RPC namespace; component/status/source enums are meant to keep label sets bounded. |
| `helios_sol_usd_divergence_pct`, `helios_sol_usd_unavailable_total` | Gauge/counter | none | Yes | Partial | OK | `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`, `RpcPipelineOrchestrator._run_ops_guard_loop`) | Ops-loop metrics. The counter counts loop cycles without a fresh canary. The divergence gauge is always 0: there is no external price to compare with. |
| `helios.orchestrator.metrics.RPCMetrics` helper | Counters/gauges/histogram | reason/status labels | Partial | Mostly | OK | `helios/orchestrator/metrics.py` (`RPCMetrics`, `init_rpc_metrics`); `rg init_rpc_metrics` | Test/helper only: nothing outside `tests/orchestrator/` imports it. Pipeline stages create the equivalent names. |

RPC and provider gaps:

| Gap | Why useful | Suggested shape and guardrail |
|---|---|---|
| RPC retry/status/error taxonomy | The latency histogram does not explain retry pressure or JSON-RPC failure modes. | Counters by method, HTTP status bucket, JSON-RPC error code bucket, retry reason and final outcome. Wrap in an `RpcClient` helper; never let metric errors alter retry/backoff. |
| Pipeline input/output funnel | Shows fetched, filtered, sampled, decoded, persisted and zero-row cycles. | Counters and gauges for DB fetched pools, active candidates, sampled/skipped counts, computed snapshots, persisted rows and zero-snapshot reasons, updated after stage state is known. |
| Side collector subscription health | Current WS metrics are broad but do not fully explain desired vs active subscriptions. | Gauges for desired subscriptions, active physical subscriptions, add/remove success/failure and queue/cap hits. Keep all updates outside subscription control-flow exceptions. |
| Enhanced discovery raw-log freshness | Runtime health tracks per-program raw-log timestamps internally, but Prometheus exposes only the matched/parsed/valid/persisted stages. | Gauge for per-program raw-log freshness or last raw-log timestamp. Keep labels bounded to enabled AMM program IDs; metric failure must not affect callback or health control flow. |
| Shared getTransaction latency | Existing cache/miss counters are useful, but latency and failure reason are missing. | Histogram for fetch latency and counter by bounded failure reason. Preserve request coalescing semantics. |
| Oracle freshness/degraded posture | The timestamp works, but dashboards need an explicit degraded state. | Gauge for `oracle_degraded` and counters for stale/no-quorum/no-price by reason. Metric failure must not affect oracle result selection. |

## Backfill, validation, DAL and reaper

These metrics are useful source surfaces, but they are not equivalent to
the live scrape targets unless an exporter or metrics adapter is explicitly
attached.

| Family or names | Type | Labels | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---|---:|---:|---:|---|---|
| `helios_backfill_pools_processed_total`, `swaps_parsed_total`, `errors_total`, `pool_duration_seconds`, `decimals_unknown_total`, `pricing_events_total`, `pricing_volume_usd_total` | Counters/histogram | dex/component/status/source/kind | process-local | Partial | Mostly | OK for metric writes; exposure deferred | `helios/backfill/orchestrator.py` (`BackfillOrchestrator.__init__`; updates in `_process_row` and `_persist`) | Registration works through the central seam; updates are best-effort. |
| Backfill `METRICS_ENABLED` pass-through | config seam | none | process-local | Yes | Yes | OK | `helios/backfill/main.py` (`main`) | Dry-run uses env parsing; DB-backed runs use `AppConfig().METRICS_ENABLED`. |
| Validation harness backfill metrics | config seam | none | process-local | Partial | Mostly | follows backfill | `helios/validation/harness.py` (`ValidationHarness._run_backfill`) | Validation can enable no-op/live registration for backfill, but still lacks scrape exposure. |
| `helios_rpc_dal_writes_total`, `helios_rpc_dal_conflicts_total`, `helios_rpc_dal_dedup_dropped_total`, `helios_rpc_pipeline_write_meta_total` | Counter | table/source; status | RPC live scrape | Yes | Mostly | OK | `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`); `helios/database/pipeline.py` (`PipelineDataAccess.store_pool_timeseries_batch`, `PipelineDataAccess.store_swap_transactions`, `PipelineDataAccess._upsert_write_meta_bulk`) | The orchestrator attaches the `rpc` factory to `DbCore`. `dal_writes_total` and `dal_conflicts_total` count `pool_timeseries` rows every cycle; `dal_dedup_dropped_total` counts duplicate `swap_transactions` rows, which exist only while swap persistence is on. `pipeline_write_meta_total` needs `enable_write_meta`, which the RPC process does not set. Other processes attach no factory. Emission is best-effort. |
| `helios_rpc_pools_reaped_total`, `helios_rpc_reaper_candidates` | Counter/gauge | reason; none | RPC live scrape | Yes | Partial | OK | `helios/database/reaper.py` (`ReaperDataAccess._metrics_adapter`, `ReaperDataAccess.reap_manual`, `ReaperDataAccess.find_reapable_by_liquidity`); `helios/orchestrator/rpc_pipeline_orchestrator.py` (`RpcPipelineOrchestrator.__init__`) | `ReaperDataAccess` reads `core._metrics` when it emits, so it sees the `rpc` factory that the orchestrator attaches after `rpc_main` builds the DAL. `pools_reaped_total` counts pools set `INACTIVE`, by `reason`: `manual`, `liquidity_threshold`, `coordinated`, and `creator_funding_blacklist` (only with `CREATOR_FUNDING_ACTION_ENABLED=true`, default `false`). In reaper dry run (`REAPER_DRY_RUN`, default `false`) only `manual` reaps count. `reaper_candidates` is set only in dry run and only when the candidate list is non-empty, so it keeps its last non-zero value once candidates drop to zero. Emission is best-effort. |

Backfill and reaper gaps:

| Gap | Why useful | Suggested shape and guardrail |
|---|---|---|
| Backfill scrape or push story | Process-local metrics are hard to observe during long runs. | Either a deliberate CLI exporter flag/port, or a Pushgateway/textfile path documented as separate from live services. Export failure must not change the backfill success/failure outcome. |
| Backfill progress | Operators need run progress and stuck-run clues. | Gauges for pools remaining, current concurrency, oldest pending pool age, tx pages scanned, truncated windows and rows written by table. |
| Reaper summary | Reaped pools by reason are scrape-visible; candidate counts outside dry run and skip reasons are not. | A candidate gauge set in every mode, zero included, and counters for skipped reasons. Reaper DB decisions must remain primary; metrics are secondary. |

## Documentation drift

`deploy/DEPLOY.md` still describes Prometheus counters as possibly zero
after a heartbeat reset. The current manager design
keeps Prometheus counters cumulative and resets only interval heartbeat
counters (@doc[85cc54d2832a496a]). The operator docs should be reconciled
before anyone relies on them for counter semantics.

## Recommended order of remaining work

Remaining work is mostly coverage depth, naming and documentation drift
outside the current Prometheus KB, and deciding whether the process-local
backfill metrics should become operator-visible. In order:

1. **Correct the remaining misleading prediction metrics and docs.** Bad
   labels and stale docs make dashboards lie. The main remaining honesty
   items are the prediction latency/error labels and the stale
   `deploy/DEPLOY.md` counter semantics.
2. **Add the missing funnel and backlog metrics.** They give the highest
   operator value for trading, prediction and RPC.
3. **Decide the backfill exposure model.** The backfill metrics are real
   but not operator-visible; choose exporter, push, textfile or retire
   before adding more. The RPC process already exports the pipeline DAL
   counters and the reaper metrics.
4. **Expand operator-facing coverage after the boundary is preserved.** The
   guardrail now covers the known risks; future additions should keep it
   that way.
