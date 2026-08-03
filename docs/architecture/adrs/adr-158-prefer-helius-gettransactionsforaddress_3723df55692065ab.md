---
id: 3723df55692065ab
kind: adr
title: "ADR-158: Prefer Helius `getTransactionsForAddress`"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 158
decision_status: accepted
previous_decision_numbers: ["ADR-121"]
summary: "ADR-158 — Prefer Helius `getTransactionsForAddress`. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-158: Prefer Helius `getTransactionsForAddress`

**Status:** Accepted

**Context:** Several approaches exist to infer first mint time (signatures fetching, initializeMint timestamp, DAS endpoints).

**Decision:** Use Helius‑exclusive `getTransactionsForAddress` with `transactionDetails:'full'`, `encoding:'jsonParsed'`, ascending `sortOrder`, `limit:100`, `maxSupportedTransactionVersion:0`, and `paginationToken`. Requires Helius Developer tier or higher.

**Consequences:**

- **Positive:** Efficient ascending replay; one call/page returns full parsed tx. Simplifies logic and reduces calls vs `getSignaturesForAddress`.
- **Negative:** Helius‑specific; costs ~100 credits/page.
