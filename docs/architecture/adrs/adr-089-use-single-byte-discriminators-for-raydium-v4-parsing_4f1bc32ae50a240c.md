---
id: 4f1bc32ae50a240c
kind: adr
title: "ADR-089: Use Single-Byte Discriminators for Raydium V4 Parsing"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 89
decision_status: accepted
summary: "ADR-089 — Use Single-Byte Discriminators for Raydium V4 Parsing. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-089: Use Single-Byte Discriminators for Raydium V4 Parsing

**Status:** Accepted

**Context:** Initial research suggested 8-byte discriminators (Anchor pattern), but Raydium V4 predates Anchor and uses custom serialization.

**Decision:** Parse all Raydium V4 instructions using single-byte discriminators at position 0.

**Consequences:**

- Positive: Correctly identifies swap (0x09, 0x0B) and liquidity (0x03, 0x04) operations. Avoids complete parsing failure from wrong discriminator size.
- Negative: Must maintain discriminator mapping manually (no IDL).
