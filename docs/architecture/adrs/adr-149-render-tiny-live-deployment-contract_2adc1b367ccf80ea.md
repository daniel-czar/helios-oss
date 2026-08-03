---
id: 2adc1b367ccf80ea
alias: "client this snow wet way insect"
kind: adr
title: "ADR-149: Render Tiny-Live Deployment Contract"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 149
decision_status: accepted
summary: "ADR-149 — Render Tiny-Live Deployment Contract. Render worker topology remains useful; XGB artifact activation assumptions require decision-funnel refresh."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-149: Render Tiny-Live Deployment Contract

**Status:** Accepted

**Posture note (2026-05-11):** The Render worker topology remains useful architecture. The XGB artifact-selection assumptions in this ADR are now historical for active posture: trading is suspended, old deployed XGB artifacts are inactive/to be superseded, and `decision_funnel_v1` activation needs fresh registry/MODEL_DIR verifier proof plus deployment/runbook evidence.

**Context:** Older ADRs described Render mainly as a database-and-cron platform. The live system now deploys as a worker-based stack with repo-bundled model artifacts, explicit schema alignment, and a supervised tiny-live rollout posture.

**Decision:** Define the current Render deployment contract as:

1. **Worker topology:** Deploy pipeline, prediction, and trading as separate Render background workers.
2. **Runtime bundle location:** Ship the canonical runtime bundle in-repo under `models/`, mounted at `/opt/render/project/src/models` in the active deployment plan.
3. **Artifact selection:** Prediction defaults to the repo-declared canonical pair under ADR-164 with `FRONTIER_USE_FAISS=false`.
4. **Rollout prerequisites:** Production deployment requires aligned `model_registry` rows/checksums and the `entry_liquidity_usd` / `6h` schema migration.
5. **Operational source of truth:** Treat the tiny-live deployment runbook and current config/runtime artifacts as the operational contract when stale inline Render comments lag behind.

**Consequences:**

- **Positive:** The documented deployment contract now matches current service topology, artifact loading, and rollout checks. Reduces ambiguity about where the canonical runtime bundle lives and how the tiny-live path is validated.
- **Negative:** Deployment truth now spans repo config, registry rows,
  migrations, and the runbook. Comments in the private deployment inventory can
  drift and need periodic reconciliation.
