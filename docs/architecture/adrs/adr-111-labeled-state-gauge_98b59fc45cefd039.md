---
id: 98b59fc45cefd039
kind: adr
title: "ADR-111: Labeled State Gauge"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 111
decision_status: accepted
summary: "ADR-111 — Labeled State Gauge. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-111: Labeled State Gauge

**Status:** Accepted
 **Context:** Need to expose connection state for monitoring. One-hot labeled pattern is Prometheus-idiomatic and the current metrics factory supports gauge labels.
 **Decision:** Expose `ws_connection_state{state="connected"}` with one-hot encoding. Do not fall back to an unlabeled numeric enum, because that makes the metric shape dishonest relative to the help text and dashboard expectations.
**Consequences:**

- **Positive:** Stable, honest Prometheus shape. Clear Grafana panels. No mixed labeled/unlabeled semantics for one metric family.
- **Implementation:** `set_state()` writes the bounded one-hot `state` label set and absorbs metric failures as observability-only.
 - **Related:** Consistent with Helios Prometheus KB (low‑cardinality labels). Prefer one‑hot labeled gauges for clarity.

------
