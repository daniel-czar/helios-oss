---
id: 35efcdef6e9c8146
kind: adr
title: "ADR-155: Per‑Mint Deduplication via Futures"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 155
decision_status: accepted
previous_decision_numbers: ["ADR-118"]
summary: "ADR-155 — Per‑Mint Deduplication via Futures. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-155: Per‑Mint Deduplication via Futures

**Status:** Accepted

**Context:** Multiple pools or concurrent triggers can request age verification for the same mint.

**Decision:** Maintain an in‑process map `mint→Future`; concurrent callers await the same Future. Combine with a semaphore cap for global concurrency.

**Consequences:**

- **Positive:** Prevents redundant RPC. Smooths bursts during token launch clusters. Simple lifecycle with `finally` cleanup.
- **Negative:** Requires careful exception propagation to all awaiters.
