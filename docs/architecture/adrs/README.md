---
id: 4e1579c664b94791
alias: "evoke profit immense siren nerve silk"
kind: index
title: "Helios Architecture Decision Records"
created: 2026-05-04
updated: 2026-11-28
domain: technical
subsystem: project_and_strategy
doc_role: index
canon_status: current
doc_status: final
summary: "Curated index for Helios ADRs, with current decision-funnel scaffold posture and XGB lineage caveats."
tags: [adr, decisions, architecture, index]
projects: [project_helios]
links:
  - rel: see_also
    id: 11600602cc16f24e
    note: "Wiki home — explanatory companion surface to the normative ADRs here"
---

# Helios Architecture Decision Records

## Charter

This is the entry point for `docs/architecture/adrs/`. Each per-ADR file under this directory carries one decision: Context → Decision → Rationale → Consequences. This README does the curatorial job: which ADRs are the live contract today, which are still active but older, which are historical or narrowed, and how to read them in operational order. It is **not** a substitute for the per-ADR files — it routes you to them.

ADRs are *normative* (they record what was decided). The wiki at [`docs/knowledge/`](../../knowledge/README.md) is *explanatory* (it tells you how the system actually behaves). Runbooks at [`docs/runbooks/`](../../runbooks/) are *operational* (they tell you what to do when). Each surface keeps its own job.

## So what - current runtime posture

If you only need the current repo-declared truth, use this posture:

- **Trading status:** new entries off by default (`TRADING_ENABLED=false`, `TRADING_DRY_RUN=true`); exits and position monitoring still run. `TRADING_DRY_RUN` skips entry buys only; exits and, with entries enabled, wallet-rebalance swaps execute.
- **Prediction status:** independent of `TRADING_ENABLED`; the default runtime family is `legacy_prediction_set`, which loads the superseded XGB-040 pair.
- **Next runtime architecture:** `decision_funnel_v1` scaffold, in the code.
- **Activation status:** off by default; `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1` selects it, and startup stops unless a promoted manifest in `model_registry` passes the activation verifier.
- **Trading boundary:** exact singleton `[1]` is the live buy signal for any future activation; durable `[0]` rows are audit-only by default; retryable no-decision writes no terminal outbox row.
- **Activation blockers:** promoted manifest/model/sidecar artifacts, registry/MODEL_DIR verifier proof, final A/B/C scoring and thresholds, final tie-break policy, final route-specific exit values, and deployment/runbook proof.

The post-`v0.10.0` wave (`v0.11.0`, `2026-04-30`) remains useful background:

- Scam-gate predicate layer is default-off serving with always-on async evidence (ADR-165).
- A Frozen T2 frontier runtime family coexists with XGB-040 via `FRONTIER_RUNTIME_FAMILY` (ADR-166).
- PumpSwap supports cashback claims and fail-closed cashback account reads (ADR-167).
- Trading-side RPC reads use per-read failover across endpoints (ADR-168).
- The Model Observatory is a local-only ML-lab viewer at `127.0.0.1:8710` (ADR-169).

## How to read this (operational reading order)

When the question is about **current repo-default buy/sell behavior**, read the decision-funnel posture first:

- [`decision_funnel_v1_current_posture`](../../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md)

When the question is about **XGB lineage**, read the tracked XGB strategy docs as superseded context:

- [`xgb_decision_layer_s1`](../../knowledge/prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md)
- [`xgb_buy_runtime_decision`](../../knowledge/prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md)
- [`xgb_sell_side_posture`](../../knowledge/trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md)

When the question is about **how prior XGB strategy was expressed in runtime, deployment, and compatibility**, read ADR-164 and ADR-149 next, but treat the XGB artifact contract as superseded lineage after the decision-funnel scaffold closeout.

For **lineage and rationale** behind older choices, use the older ADRs, but do not let XGB-era ADR text override the reference configuration and the decision-funnel posture.

Chronological private release records are not included in this reference
release.

For **why specific reconciliation passes happened**, read the dated reconciliation pages in [`docs/knowledge/project_and_strategy/`](../../knowledge/project_and_strategy/README.md).

## Recent additions (post-`v0.10.0` capability wave)

| ADR | Title |
|---|---|
| [ADR-165](adr-165-scam-gate-as-pre-execution-predicate-layer_88cff5f0df2db3f2.md) | Scam Gate as Pre-Execution Predicate Layer |
| [ADR-166](adr-166-frozen-t2-frontier-runtime-family-coexisting-with-xgb-040_51ad8d8b9ae1cf42.md) | Frozen T2 Frontier Runtime Family Coexisting with XGB-040 |
| [ADR-167](adr-167-pumpswap-cashback-lifecycle-support_f35a57651c6b64b3.md) | Pumpswap Cashback Lifecycle Support |
| [ADR-168](adr-168-multi-level-rpc-failover-for-trading-reads_473b829fc5a35a91.md) | Multi-Level RPC Failover for Trading Reads |
| [ADR-169](adr-169-model-observatory-as-first-class-local-operator-surface_a9769d2cc86e21d7.md) | Model Observatory as First-Class Local Operator Surface |

## Current posture and still-active architecture

The decisions that still describe today's platform architecture, with strategy notes updated for the decision-funnel posture.

| ADR | Title | Note |
|---|---|---|
| [Decision Funnel V1 Current Posture](../../knowledge/prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) | Decision-funnel scaffold posture | New entries off by default; scaffold in the code and opt-in; production activation blocked. |
| [ADR-149](adr-149-render-tiny-live-deployment-contract_2adc1b367ccf80ea.md) | Render Tiny-Live Deployment Contract | Three Render workers remain the deployment shape; XGB artifact assumptions need refreshed decision-funnel activation proof. |
| [ADR-164](adr-164-repo-declared-xgb-promotion-contract_e24486da7c8e3e9c.md) | Repo-Declared XGB Promotion Contract | Superseded XGB lineage after decision-funnel scaffold closeout. |

## Active older decisions

Older ADRs that are still worth trusting as part of today's architecture.

- **[ADR-037](adr-037-continuous-execution-architecture_3190a59c65578aaf.md)** — Continuous Execution Architecture. Active for the pipeline worker.
- **[ADR-039](adr-039-artifact-integrity-verification-and-registry_becabc61284eb7de.md)** — Artifact Integrity Verification and Registry. `model_registry` plus checksum verification remain core runtime protections.
- **[ADR-041](adr-041-enforced-column-ordering-for-inference_7877746ed155bf02.md)** — Enforced Column Ordering for Inference. Canonical feature order remains mandatory.
- **[ADR-046](adr-046-two-phase-mark-then-execute-position-exits_60e1692335b1ef17.md)** — Two-Phase Mark-then-Execute Position Exits. Active.
- **[ADR-059](adr-059-fail-open-vs-fail-closed-safety-philosophy_bc5fa32ea0668c8e.md)** — Fail-Open vs Fail-Closed. External security checks may fail open; internal live-entry safety controls fail closed.
- **[ADR-081](adr-081-helius-as-primary-rpc-provider_141a76135c35088c.md)** — Helius as Primary RPC Provider. Pipeline is Helius-first.
- **[ADR-119](adr-119-pipeline-owned-central-price-feed_b88b5c40c307e530.md)** — Pipeline-Owned Central Price Feed. Still belongs with the pipeline.
- **ADR-123 to ADR-126** — Staged RPC orchestrator, source-aware DAL, per-status sampling, multi-AMM decoder registry: [ADR-123](adr-123-staged-pipeline-orchestrator-decomposition_10329bfa947b0874.md), [ADR-124](adr-124-sourceaware-dal-with-writecontext-and-provenance-sidemeta_4e245fec79ff4fa9.md), [ADR-125](adr-125-perstatus-sampling-strategy-splitlist_b2b3a009fb3eb078.md), [ADR-126](adr-126-multiamm-decoder-registry-programcentric-discovery_c96e2611d22f4ab1.md).
- **ADR-130 to ADR-138** — MEV/Jito decisions; active trading-execution architecture: [ADR-130](adr-130-helius-sender-over-direct-jito-bundles_978a13ad17ec2bcf.md), [ADR-131](adr-131-trade-value-capped-adaptive-tips_55267547ee5273dd.md), [ADR-132](adr-132-manual-transaction-manipulation-for-tip-injection_df0b577e2d7481b6.md), [ADR-133](adr-133-fail-open-jito-with-standard-rpc-fallback_09769f3e7b3b3122.md), [ADR-134](adr-134-manual-sol-top-up-for-jito-tips_2501a87ddeae9c8c.md), [ADR-135](adr-135-single-transaction-tips-no-multi-tx-bundles_d8a4f4ec4029cae5.md), [ADR-136](adr-136-attempt-parameter-threading-for-tip-escalation_89eda45e53677463.md), [ADR-137](adr-137-sol-price-fallback-for-tip-calculation_8163c4cb267b5f30.md), [ADR-138](adr-138-feature-flagged-jito-integration-default-disabled_4a2ced050d13a7bc.md).
- **ADR-139 to ADR-145** — Coordinated launch detection and validation harness ADRs (subject to the renumbering noted below): [ADR-139](adr-139-labeller-reaper-separation-of-concerns_f1d9a76e814cecb2.md), [ADR-140](adr-140-heuristics-declare-applicability_6d3de38f6492a357.md), [ADR-141](adr-141-three-state-label-semantics_20495512d8f895aa.md), [ADR-142](adr-142-token-supply-from-existing-rpc-response_603816116f7cab26.md), [ADR-143](adr-143-labeller-config-as-package-init_275720569af2da7d.md), [ADR-144](adr-144-validation-harness-time-guard-bypass-strategy_8323b1c3d7d7690f.md), [ADR-145](adr-145-validation-harness-direct-prediction-invocation_9f90e0b5b50a8f25.md).

## Historical / narrowed decisions

Decisions preserved for lineage. The system either no longer behaves this way, or behaves more narrowly than the original ADR described.

- **[ADR-017](adr-017-simple-execution-approach_812436a6ebfb98d2.md)** — Simple Execution Approach. *Historical only.* Helios is no longer a single-entry-point cron-oriented deployment.
- **[ADR-022](adr-022-deployment-platform_84d1e693d398a86d.md)** — Deployment Platform. *Narrowed.* Render is still the platform; cron scheduling is no longer the deployment summary.
- **[ADR-038](adr-038-prediction-service-execution-model_dc1fc4a08dc74b4a.md)** — Prediction Service Execution Model. *Narrowed.* Service split exists; canonical live trading path no longer depends on delayed exit enrichment for its default exit contract.
- **[ADR-040](adr-040-faiss-feature-generation-within-feature-builder_6287b72d45952959.md)** — FAISS Feature Generation within Feature Builder. *Historical for canonical runtime.* No longer the active frontier-runtime dependency.
- **[ADR-047](adr-047-state-aware-two-phase-position-monitoring_4f0bb1797b4e9a85.md)** — State-Aware Two-Phase Position Monitoring. *Historical for the canonical S1 path.* The old T+15 to T+30 blind-spot model is no longer the normal live posture.
- **[ADR-069](adr-069-conformal-prediction-runtime-wrapper_1fb92acfb947e251.md)** — Conformal Prediction Runtime Wrapper. *Narrowed.* Parquet-calibration conformalization remains as compatibility support; the active runtime uses the JSON threshold companion.
- **[ADR-070](adr-070-stop-loss-deprecation-for-memecoins_950deea23d29cdc6.md)** — Stop-Loss Deprecation for Memecoins. *Narrowed.* Strategic intent survives; the live mechanism is `ENABLE_STOP_LOSS_EXITS=false`, not `STOP_LOSS_PCT=1.00`.
- **ADR-146 to ADR-148** — Prior LGBM/conformal Live Overlay. *Historical for current repo truth.* Preserves the earlier LGBM/conformal/`2x + 6h` canon that the XGB promotion lane supersedes: [ADR-146](adr-146-canonical-live-s1-contract_1743b17884c16162.md), [ADR-147](adr-147-runtime-conformal-threshold-companion-semantics_a9ac1e36b1df83aa.md), [ADR-148](adr-148-direct-s1-exit-defaults-and-legacy-enrichment-compatibility_20ebc222e34a5af8.md).

## Renumbering notes

Two structural renumberings are recorded in the per-ADR files via `previous_decision_numbers` frontmatter and described in [the dedicated numbering note](../../knowledge/project_and_strategy/numbering_note_2026-04-13_60ddc9cce51a4846.md).

| Old number | New number | Title |
|---|---|---|
| ADR-113 | [ADR-150](adr-150-token-age-via-first-supply-issuance_55ae7dce68315691.md) | Token Age via First Supply Issuance |
| ADR-114 | [ADR-151](adr-151-nonblocking-age-verification-with-inactive-gating_db374d7989c21eb5.md) | Non-Blocking Age Verification with INACTIVE Gating |
| ADR-115 | [ADR-152](adr-152-ttlbased-retry-strategy-via-pipeline-state_5588838202c518e4.md) | TTL-Based Retry Strategy via `pipeline_state` |
| ADR-116 | [ADR-153](adr-153-fivetier-token-age-classification_6f5d3cff1cc3e910.md) | Five-Tier Token Age Classification |
| ADR-117 | [ADR-154](adr-154-pagination-cap-with-heuristic-classification_4b58dd7b64a9b981.md) | Pagination Cap with Heuristic Classification |
| ADR-118 | [ADR-155](adr-155-permint-deduplication-via-futures_35efcdef6e9c8146.md) | Per-Mint Deduplication via Futures |
| ADR-119 | [ADR-156](adr-156-blocktime-fallback-chain-with-slot-cache_7d05d544ae81f914.md) | BlockTime Fallback Chain with Slot Cache |
| ADR-120 | [ADR-157](adr-157-kill-switch-via-observeonly-mode_4ce475ea8ba95d3f.md) | Kill Switch via Observe-Only Mode |
| ADR-121 | [ADR-158](adr-158-prefer-helius-gettransactionsforaddress_3723df55692065ab.md) | Prefer Helius `getTransactionsForAddress` |
| ADR-122 | [ADR-159](adr-159-circuit-breaker-for-tokenage-rpc_3536f247e62ab6d2.md) | Circuit Breaker for Token-Age RPC |
| ADR-139 | [ADR-160](adr-160-reserve-based-pricing-for-price-per-token_aff3887e4d563b1b.md) | Reserve-Based Pricing for `price_per_token` |

ADR-120 and ADR-122 are intentional gaps in the new numbering (they were renumbered to 157 and 159; the original numbers are preserved on the moved files via `previous_decision_numbers`).

The current-state numbers `ADR-113` (Return None for Uncertain Price Data), `ADR-121` (Unified PriceResolver), and `ADR-139` to `ADR-145` (coordinated launch detection / validation) were left stable to minimise downstream churn.

## Earlier implementation lineage worth knowing

The following changes materially shaped the current contract:

- Added the ex-ante liquidity gate to the live buy decision.
- Introduced canonical no-FAISS bundle names, direct `2x + 6h` defaults, and the runtime bridge.
- Corrected the conformal path so the middle band stays ambiguous `[0, 1]`.
- Aligned the buy, sell, and decision-layer documentation with the live contract.
- Added the entry-liquidity and 6h schema migration and aligned registry checksums.
- Added the current operational deployment contract.
- Promoted the XGB-040 raw-threshold runtime pair into the prediction service.
- Added the Frozen T2 binary runtime family alongside XGB-040 (ADR-166).
- Established the scam-gate database schema underpinning ADR-165.
- Added the operator-facing scam-blacklist builder consumed by the serving layer.
- Added the Model Observatory FastAPI backend (ADR-169).

## Residual open ADR questions

- The private deployment inventory retains some stale wording from the
  FAISS-era deployment view. The runbook and current runtime artifacts are
  presently more trustworthy than that historical commentary.
- The codebase still supports compatibility paths for parquet-calibration conformalization and legacy exit enrichment. Future cleanup may choose to retire them — that is a product/runtime decision, not just a docs decision.

## Current pages (per-ADR forward-pointers)

All 167 per-ADR files, grouped by `subsystem`. ADR numbers `120` and `122` are intentional gaps (renumbered to `157` and `159` respectively; see Renumbering notes above). Entries with `_(canon_status: historical)_` or `_(canon_status: mixed)_` flags are decisions whose live applicability has narrowed — see Historical / narrowed decisions for prose context.

### `pipeline_and_discovery` (97)

- [ADR-001](adr-001-language-and-framework-selection_36bcc19168ca13c9.md) — Language and Framework Selection
- [ADR-002](adr-002-database-schema-design_7393ccb20f7a5f29.md) — Database Schema Design
- [ADR-003](adr-003-complete-data-from-inception_83a195b6863dc488.md) — Complete Data from Inception
- [ADR-004](adr-004-pool-lifecycle-management_ff010bb55bcd27c6.md) — Pool Lifecycle Management
- [ADR-005](adr-005-asynchronous-api-client_f7b919fd400898b6.md) — Asynchronous API Client
- [ADR-006](adr-006-configuration-management_f6f584168c5297bb.md) — Configuration Management
- [ADR-007](adr-007-pipeline-concurrency-control_2ed0fab7e8248caa.md) — Pipeline Concurrency Control
- [ADR-008](adr-008-error-handling-strategy_d4af5d9388ac679e.md) — Error Handling Strategy
- [ADR-009](adr-009-module-organization_d388d63c22ce139b.md) — Module Organization
- [ADR-010](adr-010-monitoring-and-notification_dd3240c214b2b3a0.md) — Monitoring and Notification
- [ADR-011](adr-011-database-setup-and-reset_d94f5af896885c98.md) — Database Setup and Reset
- [ADR-012](adr-012-time-series-quality-metrics_49e8774c4474dacc.md) — Time Series Quality Metrics
- [ADR-013](adr-013-pool-discovery-strategy_44d52798755904ab.md) — Pool Discovery Strategy
- [ADR-014](adr-014-api-rate-limit-handling_d02825ac409a75a7.md) — API Rate Limit Handling
- [ADR-015](adr-015-token-holder-count-threshold_6ab28143963d864f.md) — Token Holder Count Threshold
- [ADR-016](adr-016-database-testing-approach_c844f95c6cf51003.md) — Database Testing Approach
- [ADR-017](adr-017-simple-execution-approach_812436a6ebfb98d2.md) — Simple Execution Approach _(canon_status: historical)_
- [ADR-018](adr-018-data-validation-approach_d9735cd8f16219c4.md) — Data Validation Approach
- [ADR-019](adr-019-metrics-collection_35b8c9cb022b19c5.md) — Metrics Collection
- [ADR-020](adr-020-no-historical-backfilling_b6cd09dbd871a3ed.md) — No Historical Backfilling
- [ADR-021](adr-021-separate-static-and-dynamic-data_3583106bc49d5c0b.md) — Separate Static and Dynamic Data
- [ADR-022](adr-022-deployment-platform_84d1e693d398a86d.md) — Deployment Platform _(canon_status: mixed)_
- [ADR-023](adr-023-pipeline-locking-mechanism_8d37e08be12e1ad6.md) — Pipeline Locking Mechanism
- [ADR-024](adr-024-pool-status-transition-rules_2b2cdb38e5ec1a70.md) — Pool Status Transition Rules
- [ADR-025](adr-025-database-schema-initialization_cb6fc259d89d95e7.md) — Database Schema Initialization
- [ADR-026](adr-026-api-schema-validation_9cd60fb0566fc7e3.md) — API Schema Validation
- [ADR-027](adr-027-empirical-api-analysis_651c3540991cacf2.md) — Empirical API Analysis
- [ADR-028](adr-028-type-safe-consumer-architecture_875dfb75c4d20493.md) — Type-Safe Consumer Architecture
- [ADR-029](adr-029-schema-validation-error-handling_d53d83ec9854a18c.md) — Schema Validation Error Handling
- [ADR-030](adr-030-flexible-data-type-handling_2513b6b5a6c1923f.md) — Flexible Data Type Handling
- [ADR-031](adr-031-token-metadata-deduplication_ef96dc2b44a61867.md) — Token Metadata Deduplication
- [ADR-032](adr-032-pool-auto-exclude-feature_45fe2fff08d69514.md) — Pool Auto-Exclude Feature
- [ADR-033](adr-033-enrichment-module-architecture_e35b203ba344bca8.md) — Enrichment Module Architecture
- [ADR-034](adr-034-per-pool-collection-intervals_66b43b66dd434835.md) — Per-Pool Collection Intervals
- [ADR-035](adr-035-token-supply-as-dynamic-data_ab32a9db196d3226.md) — Token Supply as Dynamic Data
- [ADR-036](adr-036-multi-level-pipeline-concurrency_57597e403e790c33.md) — Multi-Level Pipeline Concurrency
- [ADR-037](adr-037-continuous-execution-architecture_3190a59c65578aaf.md) — Continuous Execution Architecture
- [ADR-077](adr-077-blockchain-state-verification-for-crash-recovery_f8bcbff9c5bd2f39.md) — Blockchain State Verification for Crash Recovery
- [ADR-078](adr-078-websocket-subscriptions-over-polling-for-real-time-data_045c181d89264b50.md) — WebSocket Subscriptions Over Polling for Real-Time Data
- [ADR-079](adr-079-15-second-aligned-collection-cycles_e128ffbf535f8b75.md) — 15-Second Aligned Collection Cycles
- [ADR-080](adr-080-slot-anchored-reads-for-cross-account-consistency_0ad261678b6e2271.md) — Slot-Anchored Reads for Cross-Account Consistency
- [ADR-081](adr-081-helius-as-primary-rpc-provider_141a76135c35088c.md) — Helius as Primary RPC Provider
- [ADR-082](adr-082-finalized-commitment-level-for-data-consistency_0bc33b67faf28918.md) — Finalized Commitment Level for Data Consistency
- [ADR-083](adr-083-raydium-pool-state-binary-decoder-using-struct_e8ecdefaf42c51ef.md) — Raydium Pool State Binary Decoder Using Struct
- [ADR-084](adr-084-orchestrator-pattern-for-rpc-component-coordination_b78be2991ab71e5e.md) — Orchestrator Pattern for RPC Component Coordination
- [ADR-085](adr-085-separate-collectors-for-different-data-types_949594ed6417ab5a.md) — Separate Collectors for Different Data Types
- [ADR-086](adr-086-rpc-feature-flags-for-progressive-rollout_b0f708efec9f59c1.md) — RPC Feature Flags for Progressive Rollout
- [ADR-087](adr-087-in-memory-state-with-periodic-persistence-for-rpc-data_3acb7bb1dfd56811.md) — In-Memory State with Periodic Persistence for RPC Data
- [ADR-088](adr-088-websocket-subscription-deduplication-in-collectors_6e35025551b5ba44.md) — WebSocket Subscription Deduplication in Collectors
- [ADR-089](adr-089-use-single-byte-discriminators-for-raydium-v4-parsing_4f1bc32ae50a240c.md) — Use Single-Byte Discriminators for Raydium V4 Parsing
- [ADR-090](adr-090-fee-payer-as-proxy-for-unique-trader-identification_17fb06e8675a5e98.md) — Fee Payer as Proxy for Unique Trader Identification
- [ADR-091](adr-091-independent-collectors-with-subscription-deduplication_dd003f37a00ee4e3.md) — Independent Collectors with Subscription Deduplication
- [ADR-092](adr-092-pre-filter-queue-by-swap-indicators_26712cd73e766205.md) — Pre-filter Queue by Swap Indicators
- [ADR-093](adr-093-monitor-only-rollout-with-progressive-persistence_6fc77c4b4c4f881a.md) — Monitor-Only Rollout with Progressive Persistence
- [ADR-094](adr-094-parse-binary-ray-log-instead-of-json_e2747b3d8219deb3.md) — Parse Binary ray_log Instead of JSON
- [ADR-095](adr-095-async-non-blocking-persistence-pattern_afc4ce624b8272fb.md) — Async Non-Blocking Persistence Pattern
- [ADR-096](adr-096-idempotent-window-persistence-with-deduplication_fda6622104455273.md) — Idempotent Window Persistence with Deduplication
- [ADR-097](adr-097-exact-sets-for-15s-optional-hyperloglog-for-24h_dbe0e2edd59edf49.md) — Exact Sets for 15s, Optional HyperLogLog for 24h
- [ADR-098](adr-098-batch-transaction-fetching-with-configurable-size_cb19fc62f74c9133.md) — Batch Transaction Fetching with Configurable Size
- [ADR-099](adr-099-max-preserving-tx-count-15s-updates_72b64b7b93826c4a.md) — Max-Preserving tx_count_15s Updates
- [ADR-100](adr-100-usd-conversion-hierarchy_d1c4763ba5adcb68.md) — USD Conversion Hierarchy
- [ADR-101](adr-101-close-windows-before-persisting_f7aad3caf63948e9.md) — Close Windows Before Persisting
- [ADR-102](adr-102-quote-token-usd-valuation-scope_3f6ed3bcd308fb8d.md) — Quote Token USD Valuation Scope
- [ADR-103](adr-103-pool-monitoring-quote-filter_1d703922daf67e3f.md) — Pool Monitoring Quote Filter
- [ADR-104](adr-104-defer-gap-recovery-via-rest-backfill_697a7a2cc611b969.md) — Defer Gap Recovery via REST Backfill
- [ADR-105](adr-105-no-database-persistence-for-subscriptions_644873a309527627.md) — No Database Persistence for Subscriptions
- [ADR-106](adr-106-no-deduplication-at-manager-level_8071ec82e59c24c1.md) — No Deduplication at Manager Level
- [ADR-107](adr-107-preserve-numeric-id-api-internal-stable-uuids_e5c38f362c7b0c80.md) — Preserve Numeric ID API (Internal Stable UUIDs)
- [ADR-108](adr-108-separate-heartbeat-timeout-from-rpc-request-timeout_57cece14063ecdc3.md) — Separate Heartbeat Timeout from RPC Request Timeout
- [ADR-109](adr-109-infinite-retry-default-no-max-reconnection-cap_c1f1fe1c4c051234.md) — Infinite Retry Default (No Max Reconnection Cap)
- [ADR-110](adr-110-proactive-reconnection-for-leak-prevention_cf177bbdcd3cd4fe.md) — Proactive Reconnection for Leak Prevention
- [ADR-111](adr-111-labeled-state-gauge_98b59fc45cefd039.md) — Labeled State Gauge
- [ADR-112](adr-112-time-based-callback-error-throttling_b410c9a0b3161aad.md) — Time-Based Callback Error Throttling
- [ADR-113](adr-113-return-none-for-uncertain-price-data_6b9fdf35fdb04c43.md) — Return None for Uncertain Price Data
- [ADR-114](adr-114-cache-aware-monitoring-design_0429fb658f6b6e31.md) — Cache-Aware Monitoring Design
- [ADR-115](adr-115-hysteresis-thresholds-for-circuit-breakers_96e31e757b0efef8.md) — Hysteresis Thresholds for Circuit Breakers
- [ADR-116](adr-116-shadow-mode-default-for-circuit-breakers_ec9cf666058cc943.md) — Shadow Mode Default for Circuit Breakers
- [ADR-117](adr-117-mandatory-price-orientation-verification_cdfdb573cbde0ba5.md) — Mandatory Price Orientation Verification
- [ADR-118](adr-118-exponential-backoff-for-background-loops_c93890303b3f0ac5.md) — Exponential Backoff for Background Loops
- [ADR-119](adr-119-pipeline-owned-central-price-feed_b88b5c40c307e530.md) — Pipeline-Owned Central Price Feed
- [ADR-123](adr-123-staged-pipeline-orchestrator-decomposition_10329bfa947b0874.md) — Staged Pipeline Orchestrator Decomposition
- [ADR-124](adr-124-sourceaware-dal-with-writecontext-and-provenance-sidemeta_4e245fec79ff4fa9.md) — Source‑Aware DAL with WriteContext and Provenance Side‑Meta
- [ADR-125](adr-125-perstatus-sampling-strategy-splitlist_b2b3a009fb3eb078.md) — Per‑Status Sampling Strategy (Split‑List)
- [ADR-126](adr-126-multiamm-decoder-registry-programcentric-discovery_c96e2611d22f4ab1.md) — Multi‑AMM Decoder Registry & Program‑Centric Discovery
- [ADR-127](adr-127-pool-reaper-heuristic-and-schema_acc84917e7fdbb34.md) — Pool Reaper Heuristic and Schema
- [ADR-128](adr-128-dedicated-service-dals-reaperdataaccess-pattern_9bce1f4db8d16f20.md) — Dedicated Service DALs (ReaperDataAccess Pattern)
- [ADR-129](adr-129-sqlside-aggregation-for-batch-heuristics_548c9ac4c4e3173a.md) — SQL‑side Aggregation for Batch Heuristics
- [ADR-150](adr-150-token-age-via-first-supply-issuance_55ae7dce68315691.md) — Token Age via First Supply Issuance
- [ADR-151](adr-151-nonblocking-age-verification-with-inactive-gating_db374d7989c21eb5.md) — Non‑Blocking Age Verification with INACTIVE Gating
- [ADR-152](adr-152-ttlbased-retry-strategy-via-pipeline-state_5588838202c518e4.md) — TTL‑Based Retry Strategy via pipeline_state
- [ADR-153](adr-153-fivetier-token-age-classification_6f5d3cff1cc3e910.md) — Five‑Tier Token Age Classification
- [ADR-154](adr-154-pagination-cap-with-heuristic-classification_4b58dd7b64a9b981.md) — Pagination Cap with Heuristic Classification
- [ADR-155](adr-155-permint-deduplication-via-futures_35efcdef6e9c8146.md) — Per‑Mint Deduplication via Futures
- [ADR-156](adr-156-blocktime-fallback-chain-with-slot-cache_7d05d544ae81f914.md) — BlockTime Fallback Chain with Slot Cache
- [ADR-157](adr-157-kill-switch-via-observeonly-mode_4ce475ea8ba95d3f.md) — Kill Switch via Observe‑Only Mode
- [ADR-158](adr-158-prefer-helius-gettransactionsforaddress_3723df55692065ab.md) — Prefer Helius `getTransactionsForAddress`
- [ADR-159](adr-159-circuit-breaker-for-tokenage-rpc_3536f247e62ab6d2.md) — Circuit Breaker for Token‑Age RPC

### `runtime_and_services` (28)

- [ADR-038](adr-038-prediction-service-execution-model_dc1fc4a08dc74b4a.md) — Prediction Service Execution Model _(canon_status: mixed)_
- [ADR-039](adr-039-artifact-integrity-verification-and-registry_becabc61284eb7de.md) — Artifact Integrity Verification and Registry
- [ADR-040](adr-040-faiss-feature-generation-within-feature-builder_6287b72d45952959.md) — FAISS Feature Generation within Feature Builder _(canon_status: historical)_
- [ADR-041](adr-041-enforced-column-ordering-for-inference_7877746ed155bf02.md) — Enforced Column Ordering for Inference
- [ADR-042](adr-042-mvp-monitoring-via-telegram-heartbeat_68594f18b521eebc.md) — MVP Monitoring via Telegram Heartbeat
- [ADR-043](adr-043-minimum-viable-simulator-for-skew-detection_1abfdfc46759f21e.md) — Minimum Viable Simulator for Skew Detection
- [ADR-044](adr-044-transactional-prediction-ingestion_c107730131aed536.md) — Transactional Prediction Ingestion
- [ADR-045](adr-045-atomic-bankroll-management-and-reconciliation_81f99290b8d79d35.md) — Atomic Bankroll Management and Reconciliation
- [ADR-046](adr-046-two-phase-mark-then-execute-position-exits_60e1692335b1ef17.md) — Two-Phase Mark-then-Execute Position Exits
- [ADR-047](adr-047-state-aware-two-phase-position-monitoring_4f0bb1797b4e9a85.md) — State-Aware Two-Phase Position Monitoring _(canon_status: historical)_
- [ADR-048](adr-048-mandatory-and-bounded-priority-fee-mechanism_a4269e467ca5df8d.md) — Mandatory and Bounded Priority Fee Mechanism
- [ADR-049](adr-049-decoupled-database-migration-service_80c9f099215ed66e.md) — Decoupled Database Migration Service
- [ADR-050](adr-050-resilient-price-oracle-with-caching-and-fallback_e35176069246fa8a.md) — Resilient Price Oracle with Caching and Fallback
- [ADR-051](adr-051-production-secrets-management-via-platform-environment-varia_0ed666fa88e8cb02.md) — Production Secrets Management via Platform Environment Variables
- [ADR-052](adr-052-dependency-management-with-pip-tools_0c8f70ff75295884.md) — Dependency Management with pip-tools
- [ADR-053](adr-053-modular-service-oriented-data-access-layer_deadaaa6b63ec0fc.md) — Modular Service-Oriented Data Access Layer
- [ADR-054](adr-054-three-phase-transaction-pattern-for-trade-execution_a55c114d3f5ad286.md) — Three-Phase Transaction Pattern for Trade Execution
- [ADR-055](adr-055-hybrid-concurrency-model-for-synchronous-libraries_fc7ef6f815526069.md) — Hybrid Concurrency Model for Synchronous Libraries
- [ADR-056](adr-056-usdc-only-trading-strategy_16c893b36a866c1b.md) — USDC-Only Trading Strategy
- [ADR-057](adr-057-separate-exception-module-for-class-identity_281c78a3ce41d98e.md) — Separate Exception Module for Class Identity
- [ADR-058](adr-058-pool-position-cooldown-mechanism_d4c9e529fd2e9fd8.md) — Pool Position Cooldown Mechanism
- [ADR-072](adr-072-database-connection-pool-timeout-pattern_38c3bbe45874bbc5.md) — Database Connection Pool Timeout Pattern
- [ADR-073](adr-073-execution-intent-journal-for-trade-crash-recovery_5922d7bdb54f0e2d.md) — Execution Intent Journal for Trade Crash Recovery
- [ADR-074](adr-074-worker-error-recovery-pattern_47cec7a6294999e0.md) — Worker Error Recovery Pattern
- [ADR-075](adr-075-graceful-shutdown-pattern-for-long-running-services_3797263a46260ea3.md) — Graceful Shutdown Pattern for Long-Running Services
- [ADR-076](adr-076-provisional-position-creation-for-incomplete-receipts_e6060ed5ed0b5015.md) — Provisional Position Creation for Incomplete Receipts
- [ADR-149](adr-149-render-tiny-live-deployment-contract_2adc1b367ccf80ea.md) — Render Tiny-Live Deployment Contract
- [ADR-163](adr-163-production-standard-multi-rail-runtime-defaults_d03eea713353e336.md) — Production-Standard Multi-Rail Runtime Defaults

### `observability_and_operations` (15)

- [ADR-059](adr-059-fail-open-vs-fail-closed-safety-philosophy_bc5fa32ea0668c8e.md) — Fail-Open vs Fail-Closed Safety Philosophy
- [ADR-060](adr-060-shared-circuit-breaker-infrastructure_0764e1bdce42dfcf.md) — Shared Circuit Breaker Infrastructure
- [ADR-061](adr-061-progressive-slippage-escalation-for-volatile-markets_71c21caeb3fb18c5.md) — Progressive Slippage Escalation for Volatile Markets
- [ADR-062](adr-062-multi-provider-security-orchestration_8d5ec0b3cbfff6ca.md) — Multi-Provider Security Orchestration
- [ADR-063](adr-063-configuration-externalization-strategy_7904103a6ee3a94f.md) — Configuration Externalization Strategy
- [ADR-064](adr-064-stale-data-handling-with-metric-tracking_13df11ce2bb6e8ee.md) — Stale Data Handling with Metric Tracking
- [ADR-065](adr-065-sql-injection-prevention-via-enum-whitelisting_638bb9bc1b5dbe0c.md) — SQL Injection Prevention via Enum Whitelisting
- [ADR-066](adr-066-trading-pause-as-lightweight-kill-switch_e6afc6d99eb14095.md) — Trading Pause as Lightweight Kill Switch
- [ADR-067](adr-067-backward-compatibility-through-facade-pattern_5a26c87d132582b5.md) — Backward Compatibility Through Facade Pattern
- [ADR-068](adr-068-permanent-failure-classification_5f325f8408155d57.md) — Permanent Failure Classification
- [ADR-069](adr-069-conformal-prediction-runtime-wrapper_1fb92acfb947e251.md) — Conformal Prediction Runtime Wrapper _(canon_status: mixed)_
- [ADR-070](adr-070-stop-loss-deprecation-for-memecoins_950deea23d29cdc6.md) — Stop-Loss Deprecation for Memecoins _(canon_status: mixed)_
- [ADR-071](adr-071-configuration-vs-constants-separation-architecture_fef490308521c9c2.md) — Configuration vs Constants Separation Architecture
- [ADR-162](adr-162-split-lightweight-dashboard-from-grafana-deep-dive-surface_70693f689c3e8032.md) — Split Lightweight Dashboard from Grafana Deep-Dive Surface
- [ADR-169](adr-169-model-observatory-as-first-class-local-operator-surface_a9769d2cc86e21d7.md) — Model Observatory as First-Class Local Operator Surface

### `trading_and_execution` (11)

- [ADR-130](adr-130-helius-sender-over-direct-jito-bundles_978a13ad17ec2bcf.md) — Helius Sender over Direct Jito Bundles
- [ADR-131](adr-131-trade-value-capped-adaptive-tips_55267547ee5273dd.md) — Trade-Value-Capped Adaptive Tips
- [ADR-132](adr-132-manual-transaction-manipulation-for-tip-injection_df0b577e2d7481b6.md) — Manual Transaction Manipulation for Tip Injection
- [ADR-133](adr-133-fail-open-jito-with-standard-rpc-fallback_09769f3e7b3b3122.md) — Fail-Open Jito with Standard RPC Fallback
- [ADR-134](adr-134-manual-sol-top-up-for-jito-tips_2501a87ddeae9c8c.md) — Manual SOL Top-Up for Jito Tips
- [ADR-135](adr-135-single-transaction-tips-no-multi-tx-bundles_d8a4f4ec4029cae5.md) — Single-Transaction Tips (No Multi-Tx Bundles)
- [ADR-136](adr-136-attempt-parameter-threading-for-tip-escalation_89eda45e53677463.md) — Attempt Parameter Threading for Tip Escalation
- [ADR-137](adr-137-sol-price-fallback-for-tip-calculation_8163c4cb267b5f30.md) — SOL Price Fallback for Tip Calculation
- [ADR-138](adr-138-feature-flagged-jito-integration-default-disabled_4a2ced050d13a7bc.md) — Feature-Flagged Jito Integration (Default Disabled)
- [ADR-167](adr-167-pumpswap-cashback-lifecycle-support_f35a57651c6b64b3.md) — Pumpswap Cashback Lifecycle Support
- [ADR-168](adr-168-multi-level-rpc-failover-for-trading-reads_473b829fc5a35a91.md) — Multi-Level RPC Failover for Trading Reads

### `safety_and_quality_controls` (8)

- [ADR-139](adr-139-labeller-reaper-separation-of-concerns_f1d9a76e814cecb2.md) — Labeller/Reaper Separation of Concerns
- [ADR-140](adr-140-heuristics-declare-applicability_6d3de38f6492a357.md) — Heuristics Declare Applicability
- [ADR-141](adr-141-three-state-label-semantics_20495512d8f895aa.md) — Three-State Label Semantics
- [ADR-142](adr-142-token-supply-from-existing-rpc-response_603816116f7cab26.md) — Token Supply from Existing RPC Response
- [ADR-143](adr-143-labeller-config-as-package-init_275720569af2da7d.md) — Labeller Config as Package Init
- [ADR-144](adr-144-validation-harness-time-guard-bypass-strategy_8323b1c3d7d7690f.md) — Validation Harness Time Guard Bypass Strategy
- [ADR-145](adr-145-validation-harness-direct-prediction-invocation_9f90e0b5b50a8f25.md) — Validation Harness Direct Prediction Invocation
- [ADR-165](adr-165-scam-gate-as-pre-execution-predicate-layer_88cff5f0df2db3f2.md) — Scam Gate as Pre-Execution Predicate Layer

### `pricing_and_liquidity` (3)

- [ADR-121](adr-121-unified-priceresolver-and-solquoted-liquidity-usdc-wsol-only_2cbb63693169a4ba.md) — Unified PriceResolver and SOL‑quoted Liquidity (USDC/WSOL only)
- [ADR-160](adr-160-reserve-based-pricing-for-price-per-token_aff3887e4d563b1b.md) — Reserve-Based Pricing for price_per_token
- [ADR-161](adr-161-reference-pools-bypass-ordinary-monitoring-quote-filter_b74abc6fae942a1b.md) — Reference Pools Bypass Ordinary Monitoring Quote Filter

### `history_and_superseded_paths` (3)

- [ADR-146](adr-146-canonical-live-s1-contract_1743b17884c16162.md) — Canonical Live S1 Contract _(canon_status: historical)_
- [ADR-147](adr-147-runtime-conformal-threshold-companion-semantics_a9ac1e36b1df83aa.md) — Runtime Conformal Threshold Companion Semantics _(canon_status: historical)_
- [ADR-148](adr-148-direct-s1-exit-defaults-and-legacy-enrichment-compatibility_20ebc222e34a5af8.md) — Direct S1 Exit Defaults and Legacy Enrichment Compatibility _(canon_status: historical)_

### `prediction_and_models` (1)

- [ADR-166](adr-166-frozen-t2-frontier-runtime-family-coexisting-with-xgb-040_51ad8d8b9ae1cf42.md) — Frozen T2 Frontier Runtime Family Coexisting with XGB-040

### `project_and_strategy` (1)

- [ADR-164](adr-164-repo-declared-xgb-promotion-contract_e24486da7c8e3e9c.md) — Repo-Declared XGB Promotion Contract

## Generation note

A long-form scrollable view (all ADRs concatenated in numerical order, with this README as the header) can be generated from the per-ADR files under this directory, which are the source of truth.
