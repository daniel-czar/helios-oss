---
id: 141a76135c35088c
kind: adr
title: "ADR-081: Helius as Primary RPC Provider"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 81
decision_status: accepted
summary: "ADR-081 — Helius as Primary RPC Provider. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-081: Helius as Primary RPC Provider

**Status**: Accepted

**Context**: Need reliable, performant RPC access. Options: public RPC, self-hosted node, or premium provider.

**Decision**: Use Helius RPC with authenticated endpoints for both HTTP and WebSocket connections.

**Consequences**:

- Positive: 99.9% uptime SLA. Generous rate limits. Enhanced methods. Cost-effective (~$500/month).
- Negative: Vendor lock-in. External dependency. Some Helius-specific code.
