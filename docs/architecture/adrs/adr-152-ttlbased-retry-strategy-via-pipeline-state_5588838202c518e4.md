---
id: 5588838202c518e4
kind: adr
title: "ADR-152: TTL‑Based Retry Strategy via pipeline_state"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 152
decision_status: accepted
previous_decision_numbers: ["ADR-115"]
summary: "ADR-152 — TTL‑Based Retry Strategy via pipeline_state. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-152: TTL‑Based Retry Strategy via pipeline_state

**Status:** Accepted

**Context:** Transient failures or cap‑hits should not permanently misclassify tokens.

**Decision:** Store next‑attempt timestamps in `pipeline_state` under keys `token_age_retry:{mint}` (ISO8601). TTLs: `UNKNOWN`=3600s, `FRESH_UNVERIFIED`=900s, `FRESH`=min(threshold‑crossing, configured cap).

**Consequences:**

- **Positive:** Reuses existing infra; no schema change. Prevents sticky UNKNOWN/UNVERIFIED states. Predictable load.
- **Negative:** Requires periodic sweeps and robust time handling.
