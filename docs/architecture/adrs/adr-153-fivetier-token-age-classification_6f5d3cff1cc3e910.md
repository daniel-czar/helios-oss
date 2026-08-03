---
id: 6f5d3cff1cc3e910
kind: adr
title: "ADR-153: Five‑Tier Token Age Classification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 153
decision_status: accepted
previous_decision_numbers: ["ADR-116"]
summary: "ADR-153 — Five‑Tier Token Age Classification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-153: Five‑Tier Token Age Classification

**Status:** Accepted

**Context:** A binary FRESH/OLD split lacks nuance for transient conditions and unusual inits.

**Decision:** Use five classes: `FRESH`, `OLD`, `UNKNOWN`, `FRESH_UNVERIFIED`, `SUSPICIOUS`. Map business actions: only `FRESH` activates; `OLD`/`SUSPICIOUS` excluded; `UNKNOWN`/`FRESH_UNVERIFIED` retried by TTL.

**Implementation Note:**
- In the RPC service’s current phase, classification is used for enrichment flags (`potentially_established`) and observability; lifecycle remains the single writer for status transitions. Direct demotion based on `SUSPICIOUS` is intentionally not enabled (pump.fun nuance) — label‑only for now.

**Consequences:**

- **Positive:** Reduces false negatives; expressiveness for ops dashboards. Clear gating policy.
- **Negative:** Slightly more complexity in metrics and docs.
