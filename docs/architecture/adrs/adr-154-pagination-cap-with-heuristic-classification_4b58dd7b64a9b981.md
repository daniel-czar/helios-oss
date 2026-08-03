---
id: 4b58dd7b64a9b981
kind: adr
title: "ADR-154: Pagination Cap with Heuristic Classification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 154
decision_status: accepted
previous_decision_numbers: ["ADR-117"]
summary: "ADR-154 — Pagination Cap with Heuristic Classification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-154: Pagination Cap with Heuristic Classification

**Status:** Accepted

**Context:** Unlimited paging escalates cost; legitimate tokens rarely require deep scans to find first `mintTo`.

**Decision:** Cap verification at 2 pages (200 tx). If cap hits and the last tx is still within the freshness threshold, classify `FRESH_UNVERIFIED` (not `UNKNOWN`). Define informational threshold at 10 tx; `SUSPICIOUS` threshold at 50 tx.

**Consequences:**

- **Positive:** Predictable cost ceiling; protection against outliers. Heuristic reduces false negatives on active launches.
- **Negative:** Rare, legitimate deep patterns may get delayed activation pending retry.
