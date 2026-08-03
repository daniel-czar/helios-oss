---
id: 0429fb658f6b6e31
kind: adr
title: "ADR-114: Cache-Aware Monitoring Design"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 114
decision_status: accepted
summary: "ADR-114 — Cache-Aware Monitoring Design. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-114: Cache-Aware Monitoring Design

**Status:** Accepted  
**Context:** Need 1-minute monitoring granularity for divergence detection while staying within external API free tier limits (10K calls/month).  
**Decision:** Separate monitoring loop frequency from API call frequency. Run ops loop every 60 seconds but cache external API responses for 5 minutes. Monitoring tasks (canary updates, divergence checks, persistence) benefit from higher frequency, but external price validation doesn't need sub-5-minute granularity.  
**Consequences:**

* Positive: 1-minute granularity for critical monitoring. Stays within free tier saving $29/month. Detects brief divergence spikes. Achieves best of both worlds.
* Negative: External price updates only every 5 minutes. Slight complexity in cache management.

---
