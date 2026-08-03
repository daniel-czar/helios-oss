---
id: db374d7989c21eb5
kind: adr
title: "ADR-151: Non‑Blocking Age Verification with INACTIVE Gating"
created: 2026-05-04
updated: 2026-08-03
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 151
decision_status: accepted
previous_decision_numbers: ["ADR-114"]
summary: "ADR-151 — Non‑Blocking Age Verification with INACTIVE Gating. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-151: Non‑Blocking Age Verification with INACTIVE Gating

**Status:** Accepted

**Context:** Verifying age synchronously during discovery risks latency spikes and race conditions where pools are monitored before verification completes.

**Decision:** Insert newly discovered pools as `INACTIVE`. Launch background age verification (async task). Promote to `ACTIVE` only when classification is not `OLD` or `SUSPICIOUS`. Keep `OLD`/`SUSPICIOUS` `INACTIVE`.

**Scope / Applicability:**
- Applies to the Enhanced Discovery gating flow. In the current RPC pipeline
  implementation, we adopted an age-only enrichment variant: newly detected
  pools insert as `ACTIVE` and `potentially_established` is set on `OLD`, with
  lifecycle performing the exclusion when
  `EXCLUDE_ESTABLISHED_POOLS=true`. See KB “Age-Only Enrichment”
  (02251e0614fe4db7); the supporting private retrospective is withheld.

**Consequences:**

- **Positive:** Zero impact to discovery critical path; eliminates race to monitor pre‑verification. Clear, auditable state transitions.
- **Negative:** Requires background task orchestration and careful logging/metrics to preserve observability.
