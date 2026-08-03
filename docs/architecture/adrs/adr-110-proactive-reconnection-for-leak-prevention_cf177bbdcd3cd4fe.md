---
id: cf177bbdcd3cd4fe
kind: adr
title: "ADR-110: Proactive Reconnection for Leak Prevention"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 110
decision_status: accepted
summary: "ADR-110 — Proactive Reconnection for Leak Prevention. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-110: Proactive Reconnection for Leak Prevention

**Status:** Accepted
 **Context:** Long-running WS connections (weeks) risk subtle resource accumulation (unclosed timers, event handlers, buffer drift).
 **Decision:** Daily proactive reconnection at off-peak hour (3am UTC default) with graceful handoff. Track connection age; trigger when age > 24h during target hour window (±1h).
 **Consequences:**

- **Positive:** Fresh connection daily prevents slow leaks. Bounded memory growth. GC opportunity. Subscription continuity maintained via graceful handoff.
- **Negative:** Brief reconnection window (~5-10s) during off-peak. Additional code complexity for handoff sequence.
- **Implementation:** Connect new client → restore subscriptions → atomic swap → close old (5s timeout) → cleanup + GC.

------
