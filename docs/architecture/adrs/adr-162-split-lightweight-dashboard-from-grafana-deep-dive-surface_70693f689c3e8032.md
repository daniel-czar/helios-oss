---
id: 70693f689c3e8032
kind: adr
title: "ADR-162: Split Lightweight Dashboard from Grafana Deep-Dive Surface"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 162
decision_status: accepted
summary: "ADR-162 — Split Lightweight Dashboard from Grafana Deep-Dive Surface. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-162: Split Lightweight Dashboard from Grafana Deep-Dive Surface

**Status:** Accepted

**Context:** Phase-1 observability now exposes two operator-facing web
surfaces: Grafana and `helios-dashboard`. Grafana remains valuable for richer
dashboards, alerting, and historical investigation, but it is heavier than
ideal for quick mobile/browser checks. Without an explicit ADR-level statement,
the second surface can look accidental or remain invisible in the private
deployment inventory.

**Decision:** Keep the two surfaces intentionally split by job:

1. **Lightweight dashboard:** `helios-dashboard` is the fast, glanceable page for phone/browser use, showing curated service-health, pipeline, trading, and connectivity checks behind Basic auth.
2. **Grafana:** Keep Grafana as the deep-dive surface for richer dashboarding, alerting, historical exploration, and broader operator analysis.
3. **Prometheus privacy:** Prometheus remains private; the lightweight dashboard reaches it through a narrow authenticated proxy rather than exposing Prometheus directly.
4. **Discoverability:** Top-level docs and deployment references should name both surfaces explicitly so operators discover the dashboard without needing to inspect infrastructure config first.

**Consequences:**

- **Positive:** Operators get a fast mobile/browser entrypoint without giving up Grafana’s depth. The observability surfaces now have clearer intent and less accidental ambiguity.
- **Negative:** Two UIs now exist and must stay intentionally scoped to avoid drift or redundant maintenance.
