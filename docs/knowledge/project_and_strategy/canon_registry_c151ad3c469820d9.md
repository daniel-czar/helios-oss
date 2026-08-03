---
id: c151ad3c469820d9
alias: "scout miracle excuse minor link hold"
kind: kb
title: "Helios Canon Registry — Current Strategy and Runtime"
created: 2026-04-13
updated: 2026-05-11
domain: technical
subsystem: project_and_strategy
doc_role: reference
canon_status: current
doc_status: final
summary: "Present-tense answer to 'what is the system doing right now?' — suspended trading posture, decision_funnel_v1 scaffold, activation blockers, and runtime anchors."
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

# Helios Canon Registry — Current Strategy and Runtime

This page carries the present-tense answer to "what is the system doing right now?" — the suspended trading posture, the intended next prediction architecture, the activation blockers, and the config/code anchors that *together* define current truth. It is the successor to the deprecated `c151ad3c469820d9_kb_curated_entrypoint.md` (current-canon half). The historical-lineage half lives in [`history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md`](../history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md).

## So what

The current operational posture is:

- Trading is suspended.
- Prediction may still run for service health, startup, schema, metrics, and verifier checks, but not as an active trading-decision source.
- `decision_funnel_v1` is the intended next production architecture scaffold and is ready for PR/merge discussion.
- `decision_funnel_v1` is not production-active and is not final model-quality signoff.
- The old deployed XGB artifacts are inactive and expected to be superseded.

The trading boundary remains intentionally simple for future activation: exact singleton `[1]` is the buy signal; durable `[0]` rows are audit-only by default; retryable no-decision writes no terminal outbox row.

Production activation remains blocked on promoted decision-funnel manifest/model/sidecar artifacts, `model_registry` / `MODEL_DIR` verifier proof, final A/B/C scoring and thresholds, final tie-break policy, final route-specific exit values, and deployment/runbook proof.

## How to use this registry

- When current docs disagree with older narrative material, trust the decision-funnel posture page first, then this registry, then current code/config anchors below.
- Treat `buy_probability` and per-stage traces as observability/audit unless a newer activation decision says otherwise. The trading buy gate is exact singleton `[1]`.
- Treat the private deployment inventory as historical scaffolding, not as the final word on the canonical runtime contract.
- For *why we changed* (lineage, prior canon, superseded postures), see [`history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md`](../history_and_superseded_paths/strategy_lineage_ab3ce7d792ba4636.md).

## Current canonical anchors

### Decision documents

- [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) — read this first for scaffold-versus-activation truth.
- [XGB Decision Layer S1](../prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md) — superseded XGB promotion-lane lineage.
- [XGB Buy Runtime Decision](../prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md) — superseded XGB source lineage and raw-threshold gate semantics.
- [XGB Sell-Side Posture](../trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md) — superseded XGB sell-side posture lineage.

### Deployment

- [Render Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md) — deployment lineage and rollout pattern; decision-funnel activation requires a refreshed verifier-backed proof.
- Private deployment inventory *(not distributed)* — useful lineage for
  service inventory and variables. **Not** authoritative on the runtime
  contract; see the decision documents above.

### Runtime artifacts

- Private legacy artifact manifest and threshold companion *(withheld)* —
  older XGB runtime bundle names and checksums retained for lineage and
  compatibility until promoted decision-funnel artifacts supersede them.

### Config and code

- [helios/config.py](../../../helios/config.py) — defaults and activation knobs, including `FRONTIER_RUNTIME_FAMILY` and `PREDICTION_FUNNEL_ARTIFACT_NAME`.
- [helios/utils/frontier_runtime_contract.py](../../../helios/utils/frontier_runtime_contract.py) — explicit runtime-family policy for `legacy_prediction_set`, `frozen_t2_binary`, and `decision_funnel_v1`.
- [helios/prediction/funnel/](../../../helios/prediction/funnel/) — scaffold contracts, manifest validation, runner, sidecar/model/rule/arbitration seams.
- Private activation verifier *(not distributed)* — verifies promoted
  decision-funnel artifacts.
- [helios/prediction/runtime_companion.py](../../../helios/prediction/runtime_companion.py) — legacy serving semantics for XGB/conformal compatibility paths.
- [helios/trading/engine.py](../../../helios/trading/engine.py) — singleton `[1]` buy-only enforcement and fail-closed `entry_liquidity_usd` gating.
- [helios/trading/tasks/monitor.py](../../../helios/trading/tasks/monitor.py) — legacy direct exit monitoring; final decision-funnel route-exit values remain activation blockers.

### Schema / migration

- [decision_funnel_queue_retry_20260510 migration](../../../scripts/migrations/versions/decision_funnel_queue_retry_20260510.py) — schema support for `queue_disposition`, funnel trace/provenance, route-exit metadata, and retry state.
- [entry_liquidity_hold_20260413 migration](../../../scripts/migrations/versions/entry_liquidity_hold_20260413.py) — legacy schema/runtime alignment for `predictions_outbox.entry_liquidity_usd` and 6-hour hold defaults.

## Known confusions to avoid

- Staged `050` on disk is not canonical just because the file exists under `models/`.
- The old XGB runtime bundle is not live trading truth just because the artifact files still exist.
- FAISS-era frontier assumptions are historical.
- The trading decision does not stack a hidden buy-probability overlay on top of singleton `[1]`.
- `entry_liquidity_usd` remains part of the schema and fail-closed guardrail surface, not an optional afterthought.
- A private deployment inventory is not activation proof. Do not let it
  outrank verifier evidence, a promoted artifact bundle, registry rows, current
  docs, or the deployment runbook.
