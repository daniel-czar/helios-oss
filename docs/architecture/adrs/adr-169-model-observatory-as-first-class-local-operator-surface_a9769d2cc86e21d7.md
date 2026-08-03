---
id: a9769d2cc86e21d7
kind: adr
title: "ADR-169: Model Observatory as First-Class Local Operator Surface"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 169
decision_status: accepted
summary: "ADR-169 — Model Observatory as First-Class Local Operator Surface. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-169: Model Observatory as First-Class Local Operator Surface

**Status:** Accepted

**Context:** ML lab artifacts (run scorecards, confusion matrices, conformal metrics, threshold economics, pool drill-downs) accumulated under `dev/ml_lab` faster than any operator could review them via raw filesystem inspection. Grafana and `helios-dashboard` (ADR-162) cover live runtime observability but were not designed to render frozen ML lab outputs, and treating ML lab artifacts as production data would have entangled research workflows with live observability surfaces.

**Decision:** Add the Model Observatory as a local-only, read-only operator surface decoupled from production:

1. **Scope:** `deploy/observability/observatory/` ships a FastAPI backend plus a vanilla-JS frontend that reads `dev/ml_lab` run, prediction, label, and feature-frame artifacts from the local filesystem.
2. **Local URL:** `http://127.0.0.1:8710/`. Start command is `.venv/bin/python -m uvicorn deploy.observability.observatory.app:app --host 127.0.0.1 --port 8710`.
3. **Decoupling:** No production database access, no live-service dependency, and no Render deployment surface. The Model Observatory complements but does not replace Grafana or `helios-dashboard`.
4. **Views:** Scorecards, confusion matrices, conformal metrics, threshold economics / PnL estimates, pool drill-down, and run comparison.

**Consequences:**

- **Positive:** ML lab artifacts have a dedicated viewer with the right primitives (drill-down, run comparison, threshold economics) without being pulled into Grafana panels or the lightweight dashboard. Research and live-observability surfaces stay independently scoped per ADR-162.
- **Negative:** Helios now has three operator-facing surfaces (Grafana, `helios-dashboard`, Model Observatory). Documentation and onboarding must keep their scopes precise so operators reach for the right surface for the question they are asking.
