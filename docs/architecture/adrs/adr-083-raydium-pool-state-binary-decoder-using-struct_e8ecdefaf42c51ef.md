---
id: e8ecdefaf42c51ef
kind: adr
title: "ADR-083: Raydium Pool State Binary Decoder Using Struct"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 83
decision_status: accepted
summary: "ADR-083 — Raydium Pool State Binary Decoder Using Struct. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-083: Raydium Pool State Binary Decoder Using Struct

**Status**: Accepted

**Context**: Raydium pool accounts contain 752 bytes of binary data that must be parsed for real-time monitoring.

**Decision**: Use Python struct.unpack with explicit format strings for Raydium pool state parsing.

**Consequences**:

- Positive: Fast parsing. Type-safe unpacking. No external dependencies.
- Negative: Brittle to layout changes. Manual offset management. Complex format strings.
