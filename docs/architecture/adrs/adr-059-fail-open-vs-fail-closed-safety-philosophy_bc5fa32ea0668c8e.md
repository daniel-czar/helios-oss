---
id: bc5fa32ea0668c8e
kind: adr
title: "ADR-059: Fail-Open vs Fail-Closed Safety Philosophy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 59
decision_status: accepted
summary: "ADR-059 — Fail-Open vs Fail-Closed Safety Philosophy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-059: Fail-Open vs Fail-Closed Safety Philosophy

**Status:** Accepted

**Context:** The system interacts with multiple external APIs (TokenSniffer, RugCheck, CoinGecko) for security checks and pricing, as well as internal controls like trading pause functionality. A critical decision was needed on how to handle failures: should the system block operations when checks fail (fail-closed) or allow them to proceed (fail-open)?

**Decision:** Implement a dual philosophy based on the source and criticality of the check:

1. **External Dependencies (Fail-Open):** Security checks from third-party APIs use fail-open design. If TokenSniffer/RugCheck APIs are unavailable, trades proceed.
2. **Internal Safety Controls (Fail-Closed):** System-wide safety features like trading pause use fail-closed design. Any database error when checking pause status assumes the system is paused.
3. **Clear Implementation Boundaries:** The `_check_token_security()` method returns `True` on API errors, while `_is_trading_paused()` returns `True` (paused) on database errors.

**Consequences:**

- **Positive:** Maximizes trading opportunities during external API outages while maintaining strict safety for internal controls. Aligns with the moonshot-hunting strategy where missing opportunities is worse than occasional bad trades.
- **Negative:** May allow potentially unsafe trades when security APIs are down. Requires careful monitoring of bypass metrics.
