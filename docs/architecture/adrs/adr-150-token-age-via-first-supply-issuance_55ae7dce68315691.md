---
id: 55ae7dce68315691
kind: adr
title: "ADR-150: Token Age via First Supply Issuance"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 150
decision_status: accepted
previous_decision_numbers: ["ADR-113"]
summary: "ADR-150 — Token Age via First Supply Issuance. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-150: Token Age via First Supply Issuance

**Status:** Accepted

**Context:** Token “age” can be defined either by mint account initialization or by the first supply issuance (`mintTo`/`mintToChecked`). For trading and anti‑recycling detection, circulation start is most meaningful.

**Decision:** Define token age as the timestamp of the earliest `mintTo`/`mintToChecked` for the mint. Detect via Helius `getTransactionsForAddress` in ascending order with `paginationToken`, scanning both top‑level and inner instructions for Token‑2022/2020 patterns.

**Consequences:**

- **Positive:** Aligns with trader intent and Solscan “First Mint” semantics. Accurately flags recycled tokens. Robust to delayed metadata/initialize sequences.
- **Negative:** Slightly higher RPC cost vs initialize timestamp. Requires parsed transaction scanning and occasional fallbacks.
