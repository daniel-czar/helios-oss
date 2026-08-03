---
id: b410c9a0b3161aad
kind: adr
title: "ADR-112: Time-Based Callback Error Throttling"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 112
decision_status: accepted
summary: "ADR-112 — Time-Based Callback Error Throttling. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-112: Time-Based Callback Error Throttling

**Status:** Accepted
 **Context:** Callback exceptions could spam logs if a bug causes systematic failures. Need visibility without log flooding.
 **Decision:** Throttle callback error logs to at most once per minute (time-based) instead of "every 100th error" (count-based). Always increment `ws_callback_errors_total{source}` counter.
 **Consequences:**

- **Positive:** Bounded log volume during failures. Metrics always accurate. Recent error visible in logs. Time window more predictable than count.
- **Implementation:** Track `_last_callback_error_log` timestamp; log if `now - last > 60s`.
