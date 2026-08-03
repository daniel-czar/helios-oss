---
id: 6ab28143963d864f
kind: adr
title: "ADR-015: Token Holder Count Threshold"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 15
decision_status: accepted
summary: "ADR-015 — Token Holder Count Threshold. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-015: Token Holder Count Threshold

**Status:** Accepted

**Context:** Need to identify pools with new tokens vs established tokens for moonshot strategy. Initial OR logic incorrectly flagged most pools.

**Decision:** Pool marked established only if BOTH tokens exceed threshold:

1. **Token classification:** Token established if holder count exceeds configured threshold
2. **Pool flagging:** Set `potentially_established=TRUE` only when both tokens established
3. **Data preservation:** Continue collecting all pools regardless of flag

**Consequences:**

- **Positive:** Correctly identifies new token pools. Preserves all data for ML exploration.
- **Negative:** Threshold is heuristic. Quick growth may bypass detection.
