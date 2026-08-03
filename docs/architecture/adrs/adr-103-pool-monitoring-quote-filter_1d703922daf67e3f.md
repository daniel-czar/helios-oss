---
id: 1d703922daf67e3f
kind: adr
title: "ADR-103: Pool Monitoring Quote Filter"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 103
decision_status: accepted
summary: "ADR-103 — Pool Monitoring Quote Filter. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-103: Pool Monitoring Quote Filter

**Status:** Accepted 
**Context:** Limited resources require prioritizing pools with legitimate trading opportunities. 
**Decision:** Only monitor pools where exactly one side (token1 or token2) is a base‑currency mint from an allow‑list (USDC/USDT/WSOL/USD1) and the other side is a non‑base token (i.e., memecoin↔base‑currency pools). Skip other pools (memecoin↔memecoin, base↔base) after discovery. 
**Consequences:**

* **Positive:** API costs reduced 60-80%. ML trains on quality data. Avoid scam/rug pools. Token ordering (which side is quote) no longer affects monitoring eligibility.
* **Warning:** Miss early opportunities in pools where neither side is in the base‑currency allow‑list or where both sides are base‑currency mints. Manual updates required when adding new base‑currency tokens.

---
