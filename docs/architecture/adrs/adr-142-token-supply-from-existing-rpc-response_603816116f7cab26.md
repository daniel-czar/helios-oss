---
id: 603816116f7cab26
kind: adr
title: "ADR-142: Token Supply from Existing RPC Response"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 142
decision_status: accepted
summary: "ADR-142 — Token Supply from Existing RPC Response. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-142: Token Supply from Existing RPC Response

**Status:** Accepted

**Context:** The `supply_outside_pool` heuristic requires token total supply. Adding RPC calls increases latency and cost. The `getMultipleAccounts(jsonParsed)` response already contains supply data alongside decimals.

**Decision:** Extract token supply from existing RPC response with zero additional calls:

1. DecimalsCache already fetches mint accounts with `jsonParsed` encoding
2. Supply field present in parsed response: `info.supply`
3. Store in existing `tokens.supply` column (VARCHAR(50))
4. Forward capture for new tokens, backfill script for historical

**Consequences:**

- **Positive:** Zero additional RPC cost, no latency increase, leverages existing infrastructure, supply data available for other uses
- **Negative:** Depends on jsonParsed format stability, backfill required for historical tokens, supply as string requires conversion for math
