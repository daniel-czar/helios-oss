---
id: 6b9fdf35fdb04c43
kind: adr
title: "ADR-113: Return None for Uncertain Price Data"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 113
decision_status: accepted
summary: "ADR-113 — Return None for Uncertain Price Data. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-113: Return None for Uncertain Price Data

**Status:** Accepted  
**Context:** When implementing dual-source price feeds (external API + on-chain), we need to handle scenarios where both sources become stale or unavailable.  
**Decision:** Return `None`/`null` when price confidence is too low, rather than falling back to increasingly stale values (last-known-good, hardcoded constants). In our asymmetric trading strategy, forced actions with bad data guarantee losses. Returning `None` creates natural fail-safe behavior where services skip operations rather than proceeding with degraded data.  
**Consequences:**

* Positive: Prevents bad trades during outages. Simple unambiguous signal of uncertainty. Preserves optionality in existing positions. Aligns with sophisticated simplicity philosophy.
* Negative: May miss opportunities during brief data gaps. Requires all consumers to handle None case.
