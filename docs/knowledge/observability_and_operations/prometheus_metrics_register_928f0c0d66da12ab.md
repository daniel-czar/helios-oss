---
id: 928f0c0d66da12ab
alias: "myth journey addict soap patrol few"
kind: kb
title: "Prometheus Metrics Register and Gap Snapshot"
created: 2026-04-28
updated: 2026-05-11
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
summary: "Source-backed register of current Helios Prometheus exposition, metric honesty, observability-boundary risks, and missing coverage."
tags: [prometheus, metrics, observability, register]
projects: [project_helios]
code_paths:
  - helios/monitoring/
  - deploy/observability/prometheus/
links:
  - rel: see_also
    id: 85cc54d2832a496a
    note: "Prometheus metrics patterns and wiring KB"
---

# So What

This is a source-backed snapshot of Helios Prometheus metrics as of 2026-04-28,
refreshed after the Prometheus observability-boundary cleanup.

The current central metrics seam is mostly healthy: `METRICS_ENABLED=false` keeps live service `/metrics` routes reachable, returns `# metrics disabled\n`, and routes metric handles through no-op primitives instead of requiring business code to branch on the flag. The previously identified trading floor-gauge, WebSocket heartbeat, and backfill metric-write boundary risks have been fixed; remaining work is mostly coverage depth, naming/documentation drift outside the current Prometheus KB, and deciding whether process-local backfill/DAL metrics should become operator-visible.

| Verdict | Practical implication | Evidence |
|---|---|---|
| Live scrape targets exist for trading, prediction, and RPC pipeline. | Prometheus can scrape `helios-trading:9000`, `helios-prediction:9001`, and `helios-pipeline:9002` in the checked-in stack template. | `deploy/observability/prometheus/prometheus.yml.tmpl:7`, `:16`, `:25`; service startup refs below |
| Backfill and validation metrics are process-local today, not scrape-exposed. | They can be useful in tests or future push/export modes, but operators should not expect live Prometheus series from normal backfill CLI runs. | `helios/backfill/main.py:52`; `helios/backfill/orchestrator.py:213` |
| The original high-value boundary risks are now fixed. | Metric write failures should no longer affect trading rebalance flow, WebSocket heartbeat timeout/reconnect decisions, or backfill pool outcomes. | `helios/trading/worker.py:617`; `helios/providers/ws_client.py:523`; `helios/backfill/orchestrator.py:403` |
| Some metrics still work but are not fully honest. | Dashboards should avoid treating them literally until names, labels, or update semantics are corrected. | Prediction latency/error labels, some broad RPC/backfill helper surfaces, stale docs listed below |

# Reading Rules

| Field | Meaning |
|---|---|
| Exposure | `live scrape`: emitted from a service `/metrics`; `process-local`: registered in a process but no exporter is started by that entrypoint; `optional`: only works if a caller injects a metrics adapter. |
| Works | Whether the metric family is created and updated on the current source path. `Partial` usually means creation works but update coverage or serving is incomplete. |
| Honesty | Whether the metric name, help text, labels, and update sites match what the series actually measures. |
| Boundary | Whether metric failure is isolated from primary runtime behavior. Anything marked `risk` should be fixed with best-effort wrappers or a narrow, documented fail-closed safety gate. |

# Export And Scrape Wiring

| Surface | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---:|---:|---:|---|---|
| Shared factory and disabled seam | all services | Yes | Yes | OK | `helios/monitoring/metrics_base.py:326`, `:424`, `:493` | `MetricsFactory._pref` adds `helios_<service>_` unless the name already starts with `helios_`; disabled factories return no-op counters/gauges/histograms. |
| Shared `/metrics` renderer | trading, prediction, RPC | Yes | Yes | OK | `helios/monitoring/metrics_base.py:493` | Disabled mode returns `# metrics disabled\n` without calling `generate_latest`. Enabled generation failures return an error exposition response rather than raising into the app. |
| Trading exporter | live scrape | Yes | Yes | OK | `helios/trading/main.py:337`, `:504` | Trading creates `TradingMetricsManager`, initializes shared `rpc`, `jito`, and `direct_swap` factories, then starts the HTTP server. Startup exceptions around the HTTP server are logged and absorbed. |
| Prediction exporter | live scrape | Yes | Partial | OK | `helios/prediction/main.py:173`, `:231`, `:251` | Exporter wiring works; several prediction metric labels/counters are semantically loose. Constructor failures outside the central factory would still abort startup. |
| RPC pipeline exporter | live scrape | Yes | Partial | OK | `helios/orchestrator/rpc_main.py:63`; `helios/orchestrator/rpc_pipeline_orchestrator.py:144` | RPC starts `/metrics`, initializes `rpc`, `token_age`, and `sol_usd_oracle` namespaces, and attaches WS/shared-transaction metrics. |
| Prometheus scrape config | deployment template | Yes | Yes | OK | `deploy/observability/prometheus/prometheus.yml.tmpl:7` | Three DNS-based jobs target pipeline, prediction, and trading on ports `9002`, `9001`, and `9000`. |
| Backfill metrics | process-local | Partial | Mostly | OK for metric writes; exposure deferred | `helios/backfill/main.py:52`; `helios/backfill/orchestrator.py:213`; `:403` | Metrics are registered under `backfill`, and update calls use local best-effort helpers. No HTTP exporter is started by the CLI. |
| Validation harness backfill metrics | process-local | Partial | Mostly | Follows backfill | `helios/validation/harness.py:305` | Validation can pass `METRICS_ENABLED` into backfill runs, but does not create a scrape endpoint. |
| DAL/reaper optional metrics | optional | Partial | Partial | Mostly OK | `helios/database/pipeline.py:68`; `helios/database/reaper.py:65` | DAL/reaper metrics only work if `core._metrics` is set. Current production-oriented construction does not appear to attach such an adapter. |

# Boundary Risks And Current Status

The original register identified three non-backfill runtime risks and one backfill risk. The code cleanup has resolved the metric-write boundary hazards. Backfill exposure remains deliberately out of scope: the current CLI still registers process-local metrics without a scrape endpoint.

| Status | Risk | Current behavior | Why it matters | Evidence / remaining work |
|---|---|---|---|---|
| Fixed | Trading stable-floor gauges inside rebalance | `_update_floor_gauges()` catches per-mint label/set failures and logs through `_log_best_effort`; `_check_and_rebalance()` continues to plan selection and maintenance swap execution. | Metric label/set failure should not force maintenance failure backoff. | Source: `helios/trading/worker.py:602`, `:617`, `:2763`, `:2817`; regression tests in `tests/trading/test_worker.py`. |
| Fixed | WebSocket heartbeat message-age metric write | `msg_age` is computed before the metric write; only `g_time_since_last_message_seconds.set(...)` is behind `_metrics_call`. | Metric failure should not mask heartbeat timeout. | Source: `helios/providers/ws_client.py:523`. |
| Fixed | WebSocket heartbeat pong metric write | Successful ping/pong control flow updates `_last_pong_ts`; only the pong-age metric write is behind `_metrics_call`. | Metric failure should not trigger reconnect or heartbeat failure handling. | Source: `helios/providers/ws_client.py:549`. |
| Fixed for metric writes; exposure still deferred | Backfill metric writes in pool processing | Backfill now routes counter increments and histogram observations through `_inc_metric()` / `_observe_metric()` helpers. | Prometheus failures should not change pool processing outcomes, but operators still do not get a normal live scrape endpoint from CLI runs. | Source: `helios/backfill/orchestrator.py:403`, `:420`, `:763`, `:837`, `:1169`, `:1210`, `:2442`, `:2492`, `:2601`. |
| Watch | Metrics HTTP server late bind/listen failures | Service startup awaits setup helpers that schedule Uvicorn server tasks; bind failures after task creation may leave `/metrics` unavailable while the service continues. | This is an operator visibility risk, not a business-logic crash. | Consider a startup readiness confirmation for the exporter task if scrape availability becomes a rollout gate. |

# Metric Register: Trading

Trading metrics are exposed through the trading `/metrics` process when `METRICS_ENABLED=true`.

| Family or names | Type | Labels | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---|---:|---:|---:|---|---|
| `helios_trading_buys_executed_total`, `sells_executed_total`, `trades_in_profit_total`, `trades_in_loss_total` | Counter | none | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:110`; `helios/trading/logger.py:280`, `:461` | Core durable trade outcome counters. |
| `helios_trading_executor_errors_total`, `critical_errors_total` | Counter | `type` | live scrape | Yes | Mostly | OK | `helios/trading/metrics.py:122` | Error types are normalized by manager methods; useful but not a full exception taxonomy. |
| `helios_trading_sniffer_events_total` | Counter | `event` | live scrape | Partial | Partial | OK | `helios/trading/metrics.py:128`; `helios/trading/entry/screening.py:103` | Help text still says TokenSniffer, but current screening is in-house token safety. Some events such as bypass/cache-hit have no obvious live call sites. |
| `helios_trading_circuit_events_total` | Counter | `service`, `event` | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:131` | Circuit-breaker event family. |
| `helios_trading_positions_recovered_total`, `recovery_outcome_total` | Counter | stage/result on outcome | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:136` | Recovery visibility exists, but not every manual-required state has a Prom gauge. |
| `helios_trading_low_liquidity_confident_buy_candidates_total`, `entry_liquidity_gate_skips_total` | Counter | none | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:144` | Good coverage for the canonical entry-liquidity floor. |
| `helios_trading_trade_skip_total`, `rebalance_skip_total`, `rebalance_triggered_total`, `maintenance_swap_total`, `system_halt_total` | Counter | bounded reason/direction/result labels | live scrape | Yes | Mostly | OK | `helios/trading/metrics.py:153`; `helios/trading/worker.py:2808` | Rebalance-triggered metric writes are guarded, and adjacent stable-floor gauge writes are now best-effort. |
| `helios_trading_sol_usd_unavailable_total` | Counter | none | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:176`; `helios/trading/price_oracle.py:141` | Captures trading-side lookup misses against the canary price reader. |
| `helios_trading_wallet_capital_mismatch_skip_total`, `reservation_revalidation_reject_total`, `boost_flag_write_failed_total` | Counter | bounded reason labels where present | live scrape | Yes | Mostly | Watch | `helios/trading/metrics.py:180`; `:185`; `:190` | `increment_wallet_capital_mismatch_skip()` also updates manager state consumed by drift detection; that state is not purely observability. |
| Bankroll and live-buy capital gauges | Gauge | some one-hot labels | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:199` through `:283` | Includes ledger/wallet spendable capital, drift, reconciliation health, pending reservations/intents, deployable capital, and capital source. |
| Inventory gauges | Gauge | none | live scrape | Partial | Partial | OK | `helios/trading/metrics.py:287` through `:298` | `inventory_nav_usd` is useful, but can remain stale when SOL/USD valuation is unavailable. |
| Portfolio valuation gauges | Gauge | none | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:299` through `:329` | Current OPEN position count is exposed as `helios_trading_portfolio_open_positions_count`; related priced/unpriced gauges describe the latest valuation pass. |
| Entry and operational-floor gauges | Gauge | `mint` for floor ratio/breach | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:331`; `helios/trading/worker.py:602` | Metric definition is fine; update path is isolated with per-mint best-effort handling. |
| `helios_trading_executor_latency_seconds` | Histogram | `op` | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:350` | Measures executor operation latency. |
| `helios_trading_realized_pnl_usd` | Gauge | none | live scrape | Yes | Yes | OK | `helios/trading/metrics.py:284` | Current cumulative realized PnL can decrease; it is correctly exposed as a gauge without a `_total` suffix. |
| `helios_direct_swap_attempts_total`, `success_total`, `failures_total`, `latency_seconds` | Counters/histogram | `amm_type`, `direction`, `reason`, `phase` | live scrape in trading when touched | Yes | Yes | OK | `helios/trading/direct_swap/monitoring.py:43` | Update helpers are best-effort. |
| `helios_jito_submissions_total`, `tip_percentile_used_total`, `circuit_breaker_trips_total`, `fallback_total`, `circuit_breaker_state`, `tip_lamports`, `submission_duration_seconds` | Counters/gauge/histograms | bounded status/reason/percentile labels | live scrape in trading when touched | Yes | Yes | OK | `helios/trading/jito/metrics.py:42` | Lazy definitions use the `jito` namespace after trading initializes the factory. |

## Trading Gaps

| Gap | Why useful | Suggested future metric shape | Guardrail note |
|---|---|---|---|
| Entry worker funnel | Shows where candidates disappear before trade intent creation. | Counters for eligible outbox rows, claimed rows, stale prediction rejects, no-buy, no liquidity, cooldown, and successful durable intents. | Keep updates best-effort and downstream from the actual decision. |
| Outbox backlog and age | Operators need to know if prediction output is piling up. | Gauges for eligible backlog and oldest eligible row age. | Read-only DB snapshot; failures should not block trading. |
| Position lifecycle gauges | Recovery and manual reconciliation need glanceable counts. | Gauges by status: open, pending exit, manual required, ambiguous send, pending reservations, unreconciled intents. | Avoid high-cardinality pool labels. |
| Fill quality economics | Current counters do not explain slippage or quote-vs-settled quality. | Histograms for realized slippage, fees, quote latency, fill latency, and exit reason outcomes. | Instrument after durable state is written. |
| Oracle freshness in trading | `sol_usd_unavailable_total` is useful but not enough for dashboards. | Gauge for trading oracle last-success timestamp/source/degraded state. | Metric failure must not affect price-read outcome. |

# Metric Register: Prediction And Scam Gate

Prediction metrics are exposed through the prediction `/metrics` process when `METRICS_ENABLED=true`.

| Family or names | Type | Labels | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---|---:|---:|---:|---|---|
| `helios_prediction_frontier_predictions_total` | Counter | none | live scrape | Yes | Yes | OK | `helios/prediction/metrics.py:49`; `helios/prediction/workers.py:263` | Increments after successful frontier insert. |
| `helios_prediction_exit_predictions_total` | Counter | none | live scrape | Yes | Partial | OK | `helios/prediction/metrics.py:52`; `helios/prediction/workers.py:473`, `:498`, `:527` | Includes normal updates, already-updated-by-another-worker races, and self-heal insert paths; not strictly "produced by this worker." |
| `helios_prediction_errors_total` | Counter | `type` | live scrape | Yes | Partial | OK | `helios/prediction/metrics.py:80`; `helios/prediction/workers.py:215`, `:302`, `:446` | Allow-list collapses `frontier_missing_creation_time`, `frontier_batch`, and `exit_missing_creation_time` into `unexpected`. |
| `helios_prediction_latency_seconds` | Histogram | `kind` | live scrape | Yes | Misleading for exit | OK | `helios/prediction/metrics.py:96`; `helios/prediction/workers.py:272`, `:533` | Exit worker calls `record_prediction_latency()` without `kind="exit"`, so exit latency is emitted as `kind="frontier"`. Error paths generally do not record latency. |
| `helios_prediction_decision_funnel_topology_components` | Gauge | `runtime_family`, `component` | live scrape | Yes | Yes, scoped | OK | `helios/prediction/metrics.py`; `helios/prediction/main.py`; `helios/prediction/funnel/activation.py` | Set after `decision_funnel_v1` activation verification. `component` is a closed set of topology-count buckets; it does not expose model ids, route ids, artifact versions, checksums, pool addresses, or sidecar package versions. |
| `helios_prediction_scam_gate_rule_hits_total` | Counter | `rule`, `surface` | live scrape | Yes | Yes | OK | `helios/scam_gate/observability.py:62`, `:113` | Serving-path rule-hit visibility. |
| `helios_prediction_scam_gate_pass_total` | Counter | `surface` | live scrape | Yes | Yes | OK | `helios/scam_gate/observability.py:67`, `:141` | Counts clean returned candidates only; fail-open missing-discovery rows are not counted as passes. |
| `helios_prediction_scam_gate_missing_discovery_skip_total` | Counter | `surface` | live scrape | Yes | Yes | OK | `helios/scam_gate/observability.py:72`, `:130` | Captures serving rows that fail open because discovery data is missing. |
| `helios_prediction_scam_gate_active_blacklist_size` | Gauge | none | live scrape | Yes | Yes, scoped | OK | `helios/scam_gate/observability.py:80`; `helios/database/prediction.py:396` | Honest for prediction-serving context only. RPC-side scam-gate surfaces intentionally do not expose this gauge. |

## Prediction And Scam-Gate Gaps

| Gap | Why useful | Suggested future metric shape | Guardrail note |
|---|---|---|---|
| Prediction evaluation volume | Current counters show inserted predictions, not all evaluated candidates. | `helios_prediction_evaluations_total{model, outcome}` with bounded model/outcome labels. | Increment after the model call returns; absorb failures. |
| Buy-signal and prediction-set output | Operators need to know if the model is producing actionable `[1]` outputs. | Counters for `prediction_set` class, buy signal, no-buy, and confidence bucket. | Avoid per-pool labels. |
| Candidate rejection/drop reasons | Explains why frontier candidates do not become outbox rows. | Counter family by bounded reason. | Best-effort only after primary persistence or decision completes. |
| Frontier/exit backlog age | Detects worker starvation or DB/query drift. | Gauges for backlog count and oldest candidate age per worker. | Read-only query failures should not affect workers. |
| Scam-gate evaluated/blocked totals | Current pass and rule-hit counters are useful but do not directly expose total evaluated/blocked. | `scam_gate_evaluations_total{surface}` and `scam_gate_blocked_total{surface, rule}`. | Keep current logging/metrics failure isolation in `ScamGateObserver`. |
| Runtime/model identity | Dashboard panels need to identify active model/runtime bundle. | Info-style gauge with low-cardinality labels or a textfile-style deployment annotation. | Do not include dynamic paths or checksums if label churn becomes cardinality noise. |

# Metric Register: RPC Pipeline, Providers, Oracle, And Token Age

RPC, WebSocket, token-age, and SOL/USD oracle metrics are exposed through the RPC pipeline `/metrics` process when the relevant lazy handles have been touched.

| Family or names | Type | Labels | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---|---:|---:|---:|---|---|
| RPC namespace initialization | factory setup | none | live scrape | Yes | Yes | OK | `helios/orchestrator/rpc_pipeline_orchestrator.py:144` | Initializes `rpc`, `token_age`, and `sol_usd_oracle` factories with the runtime enabled mode. |
| `helios_rpc_stage_duration_seconds`, `stage_errors_total`, `cycle_duration_seconds` | Histograms/counter | stage/type labels where present | live scrape | Yes | Yes | OK | `helios/orchestrator/pipeline/cycle_pipeline.py:44` | Stage wrapper metrics are explicitly best-effort. |
| `helios_rpc_discovery_events_total`, `discovery_queue_size` | Counter/gauge | `program` on events | live scrape | Yes | Mostly | OK | `helios/orchestrator/pipeline/stages/discovery_stage.py:37` | Program label is bounded by supported discovery programs in normal operation. |
| `helios_rpc_enhanced_discovery_events_total`, `enhanced_discovery_last_event_timestamp_seconds`, `enhanced_discovery_queue_size` | Counter/gauges | `program`, `stage` | live scrape | Yes | Mostly | OK | `helios/collectors/pool_discovery_enhanced.py:187` | Stages are bounded (`matched`, `parsed`, `valid`, `persisted`). `matched` means an init marker matched for a specific program, not raw WS log intake. Runtime health enforces per-program raw-log freshness internally and logs `ENHANCED_DISCOVERY_UNHEALTHY`; dashboards should use `program`-scoped `stage="persisted"` freshness when matched init events continue. |
| `helios_rpc_skipped_snapshots_total` | Counter | `status` | live scrape | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/filter_stage.py:34` | Counts sampling skips, not decode/persist skips. |
| `helios_rpc_snapshot_errors_total`, `decimals_unknown_total`, `decode_*`, `decode_latency_seconds` | Counters/histogram | reason/component/program/decoder labels | live scrape | Yes | Mostly | OK | `helios/orchestrator/pipeline/stages/snapshot_stage.py:147` | `program` is acceptable if sourced from bounded AMM program IDs; arbitrary DB values would become a cardinality risk. |
| `helios_rpc_snapshots_success_total`, `snapshot_errors_total` from persistence | Counter | reason on errors | live scrape | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/persistence_stage.py:46` | Success means persisted snapshot rows/batches, not merely computed snapshots. |
| `helios_rpc_slot_lag` | Gauge | none | live scrape | Yes | Yes | OK | `helios/orchestrator/pipeline/stages/sync_stage.py:31` | Processed vs finalized slot lag. |
| `helios_rpc_monitored_pools` | Gauge | none | live scrape | Yes | Partial | OK | `helios/orchestrator/pipeline/stages/tx_drain_stage.py:31` | Means pools monitored by the transaction counter, not total DB pools fetched. |
| `helios_rpc_request_latency_seconds` | Histogram | `method` | live scrape in processes using `RpcClient` | Partial | Partial | OK | `helios/monitoring/metrics_rpc.py:22`; `helios/providers/rpc_client.py:293` | Useful central latency, but retry/status/error counts remain mostly internal and not all failure exits are latency-observed. |
| WebSocket connection/subscription/mux/callback metrics | Gauges/counters/histogram | bounded status/source/shard labels | live scrape | Yes | Mostly | OK | `helios/monitoring/metrics_ws.py:19` through `:139` | Definitions are broad and useful; heartbeat age/pong writes are isolated from timeout/reconnect control flow. |
| `helios_rpc_ws_connection_state` | Gauge | `state` | live scrape | Yes | Yes | OK | `helios/monitoring/metrics_ws.py:125`, `:141` | Labeled one-hot gauge for `connecting`, `connected`, `reconnecting`, and `disconnected`; unknown states map to `disconnected`. |
| `helios_rpc_ws_reconnect_attempts_total` | Counter | `attempt_number` | live scrape | Yes | Yes but cardinality watch | OK | `helios/monitoring/metrics_ws.py:48` | Attempt-number label can grow over a long-lived process. |
| Shared getTransaction metrics | Counters/gauges | none | live scrape | Yes | Yes | OK | `helios/monitoring/metrics_get_transaction.py:9`; `helios/orchestrator/rpc_pipeline_orchestrator.py:175` | Covers cache hits, coalesced waits, misses, retries, errors, inflight requests, and cache entries. Missing latency/failure-reason detail. |
| Token-age metrics | Counters/gauge/histogram | classification/source/decision labels | live scrape | Yes | Mostly | OK | `helios/monitoring/metrics_token_age.py:13` | Good coverage for verification, classification, cap hits, blocktime source, decisions, gating state, and risk-diff counts. Cached/TTL short-circuits are not fully represented. |
| SOL/USD oracle metrics | Gauges/counters | confidence/pool/reason labels | live scrape | Yes | Mostly | OK | `helios/monitoring/metrics_oracle.py:9` | Price/timestamp are "last accepted result"; operators must use timestamp age to detect staleness. |
| Volume collector pricing/reserve-source metrics | Counters | component/status/source/vault-source labels | live scrape when side collector is enabled | Yes | Mostly | OK | `helios/collectors/volume_collector.py:142` | Emits pricing decision/volume counters and reserve-source counters under the RPC namespace; label sets are intended to stay bounded by component/status/source enums. |
| Legacy canary guard metrics | Gauges/counters | none | live scrape | Partial | Partial | OK | `helios/orchestrator/rpc_pipeline_orchestrator.py:480` | Includes divergence, unavailable, guard-would-trigger, and active state. `helios_canary_guard_would_trigger_total` appears underused. |
| `helios.orchestrator.metrics.RPCMetrics` helper | Counters/gauges/histogram | reason/status labels | test/helper | Partial | Mostly | OK | `helios/orchestrator/metrics.py:11`; `rg init_rpc_metrics` | This helper is tested but does not appear to be the live staged pipeline wiring. Equivalent names are created by pipeline stages. |

## RPC And Provider Gaps

| Gap | Why useful | Suggested future metric shape | Guardrail note |
|---|---|---|---|
| RPC retry/status/error taxonomy | Current latency histogram does not explain retry pressure or JSON-RPC failure modes. | Counters by method, HTTP status bucket, JSON-RPC error code bucket, retry reason, and final outcome. | Wrap in `RpcClient` helper; never let metric errors alter retry/backoff. |
| Pipeline input/output funnel | Operators need to see fetched, filtered, sampled, decoded, persisted, and zero-row cycles. | Counters and gauges for DB fetched pools, active candidates, sampled/skipped counts, computed snapshots, persisted rows, and zero-snapshot reasons. | Avoid pool labels; update after stage state is known. |
| Side collector subscription health | Current WS metrics are broad but do not fully explain desired vs active subscriptions. | Gauges for desired subscriptions, active physical subscriptions, add/remove success/failure, and queue/cap hits. | Keep all updates outside subscription control-flow exceptions. |
| Enhanced discovery raw-log freshness | Runtime health tracks per-program raw-log timestamps internally, but Prometheus exposes only matched/parsed/valid/persisted enhanced-discovery stages. | Gauge for per-program raw-log freshness or last raw-log timestamp. | Keep labels bounded to enabled AMM program IDs; metric failure must not affect callback or health control flow. |
| Shared getTransaction latency | Existing cache/miss counters are useful, but latency and failure reason are missing. | Histogram for fetch latency and counter by bounded failure reason. | Preserve request coalescing semantics. |
| Oracle freshness/degraded posture | Existing timestamp works, but dashboards need explicit degraded state. | Gauge for `oracle_degraded` and counters for stale/no-quorum/no-price by reason. | Metric failure must not affect oracle result selection. |

# Metric Register: Backfill, Validation, DAL, And Reaper

These metrics are useful source surfaces but are not equivalent to the live scrape targets unless an exporter or metrics adapter is explicitly attached.

| Family or names | Type | Labels | Exposure | Works | Honesty | Boundary | Evidence | Notes |
|---|---|---|---|---:|---:|---:|---|---|
| `helios_backfill_pools_processed_total`, `swaps_parsed_total`, `errors_total`, `pool_duration_seconds`, `decimals_unknown_total`, `pricing_events_total`, `pricing_volume_usd_total` | Counters/histogram | dex/component/status/source/kind | process-local | Partial | Mostly | OK for metric writes; exposure deferred | `helios/backfill/orchestrator.py:213`; `:403`; `:763`; `:837`; `:1169`; `:1210`; `:2442`; `:2492`; `:2601` | Registration works through the central seam, normal CLI runs do not expose `/metrics`, and updates are best-effort. |
| Backfill `METRICS_ENABLED` pass-through | config seam | none | process-local | Yes | Yes | OK | `helios/backfill/main.py:52`, `:60`, `:73` | Dry-run uses env parsing; DB-backed runs use `AppConfig().METRICS_ENABLED`. |
| Validation harness backfill metrics | config seam | none | process-local | Partial | Mostly | follows backfill | `helios/validation/harness.py:305` | Validation can enable no-op/live registration for backfill, but still lacks scrape exposure. |
| DAL write/conflict metrics | Counter | table/source | optional | Partial | Partial | OK | `helios/database/pipeline.py:68`, `:1124` | Only emitted if a metrics factory/adapter is attached to `core._metrics`. No live caller was found attaching one. |
| Reaper metrics | Counter/gauge | reason or none | optional | Partial | Partial | OK | `helios/database/reaper.py:65`, `:94` | Same optional adapter pattern as DAL metrics. Live `ReaperDataAccess(core)` does not attach metrics by itself. `pools_reaped_total{reason="creator_funding_blacklist"}` is now emitted from the WS3 reaper-owned creator-funding action path when the optional adapter exists. |

## Backfill And DAL Gaps

| Gap | Why useful | Suggested future metric shape | Guardrail note |
|---|---|---|---|
| Backfill scrape or push story | Current process-local metrics are hard to observe during long runs. | Either a deliberate CLI exporter flag/port or a Pushgateway/textfile path documented as separate from live services. | Export failure must not change backfill success/failure outcome. |
| Backfill progress | Operators need run progress and stuck-run clues. | Gauges for pools remaining, current concurrency, oldest pending pool age, tx pages scanned, truncated windows, and rows written by table. | Best-effort only; no pool-address labels. |
| DAL adapter wiring | Existing optional counters are mostly invisible. | Decide whether the live RPC process should attach a factory to `DbCore`, or retire/convert optional metrics. | If attached, creation/update must be wrapped and label sets bounded. |
| Reaper summary | Reaper decisions affect lifecycle cleanliness but are not scrape-visible today. | Counters/gauges for candidates, reaped by reason, dry-run candidates, and skipped reasons. | Reaper DB decisions must remain primary; metrics are secondary. |

# Doc And Dashboard Drift

| Drift | Current truth | Practical implication | Evidence |
|---|---|---|---|
| `deploy/DEPLOY.md` still describes Prometheus counters as possibly zero after heartbeat reset. | Current manager design keeps Prometheus counters cumulative and resets only interval heartbeat counters. | Operator docs should be reconciled before relying on them for counter semantics. | `docs/knowledge/85cc54d2832a496a_kb_prometheus_metrics.md:60`; `deploy/DEPLOY.md:75` |

# Recommended Workstream Order

| Order | Work item | Why first | Notes |
|---|---|---|---|
| 1 | Correct remaining misleading prediction metrics/docs | Bad labels and stale docs make dashboards lie. | Prediction latency/error labels and stale `deploy/DEPLOY.md` counter semantics are the main remaining honesty items. |
| 2 | Add missing funnel/backlog metrics | These give the highest operator value for trading/prediction/RPC. | Keep label sets bounded and updates best-effort. |
| 3 | Decide backfill/DAL exposure model | Current metrics are real but not operator-visible. | Choose exporter/push/textfile/retire before adding more. |
| 4 | Expand operator-facing coverage after the boundary is preserved | The guardrail is now covered for the known risks; future additions should keep it that way. | Every metric addition/deletion/rename should update this register. |

# Evidence Notes

This register was built from current source inspection plus focused service/layer review passes, then refreshed after the 2026-04-28 Prometheus cleanup commits. It intentionally favors code anchors over historical intent. When this document conflicts with older Prometheus notes, treat this document as the newer snapshot.
