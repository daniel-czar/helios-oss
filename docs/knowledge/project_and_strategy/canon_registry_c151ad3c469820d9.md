---
id: c151ad3c469820d9
alias: "scout miracle excuse minor link hold"
kind: kb
title: "Helios Canon Registry — Current Strategy and Runtime"
created: 2026-04-13
updated: 2026-11-28
domain: technical
subsystem: project_and_strategy
doc_role: reference
canon_status: current
doc_status: final
summary: "The reference configuration: default trading posture, decision_funnel_v1 scaffold, activation blockers, and runtime anchors."
tags: [canon, strategy, contract, runtime, registry]
projects: [project_helios]
code_paths:
  - helios/config.py
  - helios/utils/frontier_runtime_contract.py
  - helios/prediction/funnel/
  - helios/prediction/runtime_companion.py
  - helios/trading/engine.py
  - helios/trading/tasks/monitor.py
links:
  - rel: see_also
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 7abbd949ee9c6089
    note: "Superseded XGB decision layer S1 lineage"
  - rel: see_also
    id: 904945baa3c94be6
    note: "Superseded XGB buy-runtime lineage"
  - rel: see_also
    id: f2b5bb162072995b
    note: "Superseded XGB sell-side posture"
  - rel: see_also
    id: 8512427664be4b3c
    note: "Render tiny-live deployment plan"
---

# Helios canon registry

This page describes the reference configuration, the code plus its shipped
defaults: the trading posture, the intended next prediction architecture,
the activation blockers, and the config and code anchors that together
define the canonical runtime. It replaced the current-canon half of the
deprecated curated entry point and keeps that page's id. The historical-lineage half,
with the prior canon and superseded postures, is in
[`history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md`](../history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md).

## Reference configuration

- New trading entries are off by default (`TRADING_ENABLED=false`,
  `TRADING_DRY_RUN=true`); exits and position monitoring still run.
  `TRADING_DRY_RUN` skips entry buys only: exits and, with entries enabled,
  wallet-rebalance swaps execute on chain.
- Prediction runs independently of `TRADING_ENABLED`, with the
  `legacy_prediction_set` runtime family by default.
- `decision_funnel_v1` is the intended next production architecture
  scaffold. It runs only with `FRONTIER_RUNTIME_FAMILY=decision_funnel_v1`.
- The `legacy_prediction_set` defaults name the superseded XGB-040 pair
  (`frontier_model_xgb_buy_v1`). This distribution ships no trained
  artifacts, and promoted decision-funnel artifacts are to replace the pair.

Production activation needs:

- promoted decision-funnel manifest/model/sidecar artifacts;
- `model_registry` / `MODEL_DIR` verifier proof;
- final A/B/C scoring and thresholds;
- the final tie-break policy;
- final route-specific exit values;
- deployment/runbook proof.

## Trading boundary

The trading boundary is intentionally simple for a future activation:

- Exact singleton `[1]` is the buy signal. The trading decision does not stack
  a hidden buy-probability overlay on top of it.
- `buy_probability` and per-stage traces are observability and audit, unless
  a newer activation decision says otherwise.
- Durable `[0]` rows are audit-only by default.
- A retryable no-decision writes no terminal outbox row.
- `entry_liquidity_usd` is part of the schema and the fail-closed guardrail
  surface, not an optional afterthought.

## Precedence

When current docs disagree with older narrative material, trust the
decision-funnel posture page first, then this registry, then the code and
config anchors below.

A private deployment inventory *(not distributed)* is useful lineage for
service inventory and variables. It is historical scaffolding, **not**
authoritative on the runtime contract and not activation proof. Do not let it
outrank verifier evidence, a promoted artifact bundle, registry rows, current
docs or the deployment runbook.

## Anchors

### Decision documents

- [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md)
  — read this first for scaffold-versus-activation truth.
- [XGB Decision Layer S1](../prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md)
  — superseded XGB promotion-lane lineage.
- [XGB Buy Runtime Decision](../prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md)
  — superseded XGB source lineage and raw-threshold gate semantics.
- [XGB Sell-Side Posture](../trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md)
  — superseded XGB sell-side posture lineage.

### Deployment

- [Render Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)
  — deployment lineage and rollout pattern; decision-funnel activation
  requires a refreshed verifier-backed proof.

### Runtime artifacts

- Private legacy artifact manifest and threshold companion *(withheld)* —
  older XGB runtime bundle names and checksums, retained for lineage and
  compatibility until promoted decision-funnel artifacts supersede them.

### Config and code

- [helios/config.py](../../../helios/config.py) — defaults and activation
  knobs, including `FRONTIER_RUNTIME_FAMILY` and
  `PREDICTION_FUNNEL_ARTIFACT_NAME`.
- [helios/utils/frontier_runtime_contract.py](../../../helios/utils/frontier_runtime_contract.py)
  — explicit runtime-family policy for `legacy_prediction_set`,
  `frozen_t2_binary` and `decision_funnel_v1`.
- [helios/prediction/funnel/](../../../helios/prediction/funnel/) — scaffold
  contracts, manifest validation, runner, sidecar/model/rule/arbitration
  seams.
- Private activation verifier *(not distributed)* — verifies promoted
  decision-funnel artifacts.
- [helios/prediction/runtime_companion.py](../../../helios/prediction/runtime_companion.py)
  — legacy serving semantics for XGB/conformal compatibility paths.
- [helios/trading/engine.py](../../../helios/trading/engine.py) — singleton
  `[1]` buy-only enforcement and fail-closed `entry_liquidity_usd` gating.
- [helios/trading/tasks/monitor.py](../../../helios/trading/tasks/monitor.py)
  — legacy direct exit monitoring; the final decision-funnel route-exit values
  are among the activation blockers.

### Schema and migrations

- [decision_funnel_queue_retry_20260510 migration](../../../scripts/migrations/versions/decision_funnel_queue_retry_20260510.py)
  — schema support for `queue_disposition`, funnel trace/provenance,
  route-exit metadata and retry state.
- [entry_liquidity_hold_20260413 migration](../../../scripts/migrations/versions/entry_liquidity_hold_20260413.py)
  — legacy schema/runtime alignment for `predictions_outbox.entry_liquidity_usd`
  and 6-hour hold defaults.

## Known confusions

- Staged `050` on disk is not canonical just because the file exists under
  `models/`.
- Artifact files on disk select nothing. `FRONTIER_RUNTIME_FAMILY` and the
  artifact-name settings pick what prediction loads.
- FAISS-era frontier assumptions are historical.
