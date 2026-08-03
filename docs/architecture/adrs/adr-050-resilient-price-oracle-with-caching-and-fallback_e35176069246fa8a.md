---
id: e35176069246fa8a
kind: adr
title: "ADR-050: Resilient Price Oracle with Caching and Fallback"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 50
decision_status: accepted
summary: "ADR-050 — Resilient Price Oracle with Caching and Fallback. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-050: Resilient Price Oracle with Caching and Fallback

**Status:** Accepted

**Context:** ExecutedTradesLogger needs SOL/USD conversion for fee calculations. External API failure would break trade logging atomicity.

**Decision:** Implement PriceOracle with resilience features:

1. **Single Purpose:** Only provides SOL/USD price (not token prices).
2. **TTL Cache:** Reduce API calls with configurable cache duration.
3. **Fallback Price:** Return configured fallback on API failure.
4. **CoinGecko Source:** Use stable public API endpoint.

**Consequences:**

- **Positive:** High uptime for logging. Guaranteed atomicity. Minimal performance impact.
- **Negative:** External dependency. Small inaccuracy risk with fallback price.
