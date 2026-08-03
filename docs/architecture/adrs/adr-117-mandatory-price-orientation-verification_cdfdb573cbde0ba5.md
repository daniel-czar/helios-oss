---
id: cdfdb573cbde0ba5
kind: adr
title: "ADR-117: Mandatory Price Orientation Verification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 117
decision_status: accepted
summary: "ADR-117 — Mandatory Price Orientation Verification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-117: Mandatory Price Orientation Verification

**Status:** Accepted  
**Context:** AMM pools can be oriented as either Token1/Token2 or Token2/Token1. Assuming orientation without verification causes price inversion errors (e.g., 0.005 instead of 200).  
**Decision:** Always verify token ordering in reference pools and apply inversion when necessary. Check actual mint addresses against WSOL_MINT constant, not pool metadata. This bug was caught during cross-model review.  
**Consequences:**

* Positive: Prevents catastrophic price errors. Handles any pool orientation. Fail-fast on configuration errors. Validates critical assumptions.
* Negative: Requires explicit mint address constants. Additional validation on every snapshot.

---
