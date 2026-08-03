---
id: 68594f18b521eebc
kind: adr
title: "ADR-042: MVP Monitoring via Telegram Heartbeat"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 42
decision_status: accepted
summary: "ADR-042 — MVP Monitoring via Telegram Heartbeat. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-042: MVP Monitoring via Telegram Heartbeat

**Status:** Accepted

**Context:** Prediction Service needs observability but full Prometheus/Grafana stack is out of scope for MVP.

**Decision:** Use existing Telegram infrastructure for monitoring:

1. **PredictionMetricsManager:** Aggregates metrics in memory.
2. **Periodic Heartbeat:** Sends summary to Telegram at configured intervals.
3. **Critical Alerts:** Immediate notifications for failures bypass heartbeat schedule.

**Consequences:**

- **Positive:** Minimal implementation overhead. No new infrastructure. Sufficient for MVP.
- **Negative:** No historical analysis. No charting. Text-based monitoring only.
