---
id: 39452cef88e74480
alias: "deer city desk balcony inmate divorce"
kind: index
title: "Project & Strategy"
created: 2026-05-04
updated: 2026-08-03
domain: technical
subsystem: project_and_strategy
doc_role: index
canon_status: current
doc_status: final
summary: "Repo-level scope, suspended trading posture, decision_funnel_v1 scaffold, glossary, and the project-wide canon registry."
tags: [project, strategy, canon, glossary, helios]
projects: [project_helios]
code_paths:
  - helios/config.py
links:
  - rel: see_also
    id: c151ad3c469820d9
    note: "Retained compatibility shim; current and historical content has already been split into the lane successors"
---

# Project & Strategy

## Charter

This lane carries the present-tense answer to "what is the system doing right now?" It owns repo-level scope, the suspended trading posture, the decision-funnel scaffold/activation boundary, the glossary, and the project-wide canon registry. If you need to know what is true *today* about Helios's strategy, you start here.

This lane is deliberately thin on implementation detail. It states *what* the contract is, not *how* it is implemented.

## Near-MECE seams

- **Looks adjacent but lives elsewhere — model runtime semantics:** how the frontier and exit models actually run, score, and threshold → see [`prediction_and_models/`](../prediction_and_models/README.md). Reason: implementation belongs with the models, not the contract.
- **Looks adjacent but lives elsewhere — execution mechanics:** how a buy/sell signal turns into an on-chain transaction → see [`trading_and_execution/`](../trading_and_execution/README.md). Reason: same separation — contract here, execution there.
- **Looks like ours but is normative, not explanatory — ADRs and architecture overview:** [`docs/architecture/da3349d4a7994708_architecture_overview.md`](../../architecture/da3349d4a7994708_architecture_overview.md), [`docs/architecture/4e1579c664b94791_ADRs.md`](../../architecture/4e1579c664b94791_ADRs.md). Reason: ADRs are decisions, this lane is explanation.

## Current pages

- `reference`: [Helios Canon Registry — Current Strategy and Runtime](canon_registry_c151ad3c469820d9.md) — present-tense answer to "what is the system doing right now?": trading suspended, prediction may run for health, decision-funnel scaffold ready for PR/merge discussion, activation blocked. (Successor to the deprecated curated entrypoint; preserves id `c151ad3c469820d9`.)
- `reference`: [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) — model-runtime scaffold versus production activation truth.
- `concept` (`canon_status: historical`): [Reconciliation Note — 2026-04-30 (post-v0.10.0 capability wave)](reconciliation_2026-04-30_c809e9afdb6540d6.md) — snapshot of the post-`v0.10.0` reconciliation pass: ADR-165..169 added five decisions on top; canonical S1 contract from ADR-164 unchanged.
- `concept` (`canon_status: historical`): [Reconciliation Note — 2026-04-24 (XGB promotion contract pass)](reconciliation_2026-04-24_ec6e2c044f8b465d.md) — snapshot of the XGB promotion contract freeze: ADR-164 as canonical overlay; no-FAISS `xgb_buy_v1`; singleton raw-threshold gate; direct `4x + 6h`.
- `concept` (`canon_status: historical`): [Numbering Note — 2026-04-13 (ADR renumbering pass)](numbering_note_2026-04-13_60ddc9cce51a4846.md) — token-age block ADR-113..122 renumbered to ADR-150..159; reserve-based pricing ADR-139 renumbered to ADR-160. Structured equivalent lives on `previous_decision_numbers` on each renumbered per-ADR file.

## Related architecture (non-wiki)

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
- [Engineering Primer](../../architecture/536ea7cf2baf447f_engineering_primer.md)
- [ADR Index](../../architecture/4e1579c664b94791_ADRs.md)

## Related runbooks

- [Render Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md)

## Code paths

- `helios/config.py` — canonical strategy defaults and feature flags

The legacy XGB artifact lineage and private deployment inventory referenced by
this lane are deliberately not distributed.

## Historical / superseded

See [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) for prior strategy canon (older decision-layer rationales, the LGBM/FAISS-era contract, and predecessor sell-side postures).

## Known gaps

- The legacy flat curated entrypoint remains as an id-compatible routing shim;
  its substantive current and historical content already lives in the lane
  successors.
- A standalone glossary page does not yet exist. To be created when the first concrete need arises — not pre-emptively.
