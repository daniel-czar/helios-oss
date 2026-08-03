---
id: b74abc6fae942a1b
kind: adr
title: "ADR-161: Reference Pools Bypass Ordinary Monitoring Quote Filter"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
doc_status: final
decision_number: 161
decision_status: accepted
summary: "ADR-161 — Reference Pools Bypass Ordinary Monitoring Quote Filter. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-161: Reference Pools Bypass Ordinary Monitoring Quote Filter

**Status:** Accepted

**Context:** ADR-103 defines the ordinary monitoring filter: only keep pools where exactly one side is a base-currency mint from the allow-list and the other side is a non-base token. That rule is correct for normal monitored and tradeable pools, but the runtime also depends on explicit reference/oracle pools such as `WSOL/USDC` and `WSOL/USD1` for SOL/USD valuation and direct-USD parity. Applying ADR-103 to those infrastructure pools causes them to be dropped whenever both sides are allowlisted base-currency mints, which breaks the oracle/reference lane while docs and config still present it as live.

**Decision:** Treat explicit reference/oracle pools as a separate category from ordinary monitored pools:

1. Preserve `is_reference_pool=True` pools even when both sides are base-currency allow-list mints.
2. Continue applying ADR-103's XOR quote filter only to non-reference pools.
3. Do not broaden ordinary monitoring to all base↔base pools; the exception is limited to explicit reference infrastructure pools.
4. Keep the committee/reference-pool contract explicit in docs and runtime so operator expectations and implementation stay aligned.

**Consequences:**

- **Positive:** `WSOL/USDC`, `WSOL/USD1`, and similar committee pools remain available to the snapshot/oracle pipeline without widening the normal monitored universe. ADR-103 stays valid for discovery and ordinary tradeability.
- **Negative:** A small number of intentional base↔base reference pools now survive early filtering, so downstream collector and observability code must tolerate them as infrastructure inputs rather than treat them as filter regressions.
