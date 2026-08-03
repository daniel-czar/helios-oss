---
id: 9bce1f4db8d16f20
kind: adr
title: "ADR-128: Dedicated Service DALs (ReaperDataAccess Pattern)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 128
decision_status: accepted
summary: "ADR-128 — Dedicated Service DALs (ReaperDataAccess Pattern). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-128: Dedicated Service DALs (ReaperDataAccess Pattern)

**Status:** Accepted

**Context:** Workers historically reached into `DbCore._execute_query_async` via facades, creating tight coupling and brittle call sites. As new background services appear (e.g., reaper), we need service‑specific DALs with stable, typed interfaces and encapsulated SQL.

**Decision:** Establish first‑class, service‑scoped DAL modules and wire them via lazy properties on `DatabaseHandler`.

1. Implement `helios/database/reaper.py` with `ReaperDataAccess`: `reap_manual`, `find_reapable_by_liquidity`, `reap_by_liquidity`, and `reap_by_addresses` for ops/testing.  
2. Return simple Python types / TypedDicts; use named parameters; raise `QueryError` on DB errors; optional metrics hooks.  
3. Keep config at the edge: DAL methods take explicit params; workers derive from `AppConfig`.  
4. Add `DatabaseHandler.reaper` lazy property; workers never touch `core` directly.

**Consequences:**

- Positive: Strong separation of concerns; improved testability; stable contracts; prevents DAL bloat.  
- Negative: More modules/boilerplate; an extra indirection through the handler; discipline required to add DALs per service.
