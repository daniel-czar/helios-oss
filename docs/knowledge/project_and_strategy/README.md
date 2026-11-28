---
id: 39452cef88e74480
alias: "deer city desk balcony inmate divorce"
kind: index
title: "Project & Strategy"
created: 2026-05-04
updated: 2026-11-28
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
    note: "Canon registry: the system's state at suspension"
---

# Project & Strategy

This lane answers "what was the system doing when trading was suspended?" It
owns repo-level scope, the suspended trading posture, the boundary between the
decision-funnel scaffold and its activation, and the project-wide canon
registry. It states *what* the contract is; the lanes under "Lives elsewhere"
say *how* the models and the execution code implement it.

## Pages

| Page | Role | What it answers |
| :-- | :-- | :-- |
| [Helios Canon Registry — Current Strategy and Runtime](canon_registry_c151ad3c469820d9.md) | `reference` | The state at suspension: trading suspended, prediction run only for health, the scaffold not active, the activation blockers, the code anchors. Keeps the id `c151ad3c469820d9` of the deprecated curated entry point. |
| [Decision Funnel V1 Current Posture](../prediction_and_models/decision_funnel_v1_current_posture_cb98a884e28b374d.md) | `reference`, in `prediction_and_models/` | Model-runtime scaffold versus production activation. |
| [Reconciliation Note — 2026-04-30 (post-v0.10.0 capability wave)](reconciliation_2026-04-30_c809e9afdb6540d6.md) | `concept`, historical | After `v0.10.0`, ADR-165..169 added five decisions; the canonical S1 contract from ADR-164 was unchanged. |
| [Reconciliation Note — 2026-04-24 (XGB promotion contract pass)](reconciliation_2026-04-24_ec6e2c044f8b465d.md) | `concept`, historical | The XGB promotion contract freeze: ADR-164 as canonical overlay; no-FAISS `xgb_buy_v1`; singleton raw-threshold gate; direct `4x + 6h`. |
| [Numbering Note — 2026-04-13 (ADR renumbering pass)](numbering_note_2026-04-13_60ddc9cce51a4846.md) | `concept`, historical | ADR-113..122 (token age) became ADR-150..159; ADR-139 (reserve-based pricing) became ADR-160. The renumbered ADR files carry the old numbers in `previous_decision_numbers`. |

Historical pages carry `canon_status: historical`.

## Lives elsewhere

| Topic | Lane |
| :-- | :-- |
| How the frontier and exit models run, score and threshold | [`prediction_and_models/`](../prediction_and_models/README.md) |
| How a buy or sell signal becomes an on-chain transaction | [`trading_and_execution/`](../trading_and_execution/README.md) |
| Prior strategy canon: older decision-layer rationales, the LGBM/FAISS-era contract, predecessor sell-side postures | [`history_and_superseded_paths/`](../history_and_superseded_paths/README.md) |

## Related architecture and runbooks

- [Architecture Overview](../../architecture/da3349d4a7994708_architecture_overview.md)
  and the [ADR Index](../../architecture/adrs/README.md) — normative: ADRs are
  decisions, this lane is explanation.
- [Engineering Primer](../../architecture/536ea7cf2baf447f_engineering_primer.md)
- [Historical Tiny-Live Deployment Plan](../../runbooks/8512427664be4b3c_render_tiny_live_deployment_plan.md) (Render)

## Code

- `helios/config.py` — canonical strategy defaults and feature flags

The legacy XGB artifact lineage and private deployment inventory referenced by
this lane are deliberately not distributed.

## Known gaps

- No standalone glossary page exists. One will be written when the first
  concrete need arises.
