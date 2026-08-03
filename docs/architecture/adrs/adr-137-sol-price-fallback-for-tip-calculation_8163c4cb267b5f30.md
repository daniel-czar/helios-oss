---
id: 8163c4cb267b5f30
kind: adr
title: "ADR-137: SOL Price Fallback for Tip Calculation"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 137
decision_status: accepted
summary: "ADR-137 — SOL Price Fallback for Tip Calculation. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-137: SOL Price Fallback for Tip Calculation

**Status:** Accepted

**Context:** Jito tip caps depend on estimating trade value in SOL (via SOL/USD price). The SOL price oracle may be temporarily unavailable or stale, but tip calculation still needs to function conservatively.

**Decision:** Use a fixed fallback SOL/USD price for tip cap calculations when runtime price resolution is unavailable.

1. When the shared `PriceResolver` or SOL/USD reference feed cannot provide a fresh price, fall back to a conservative constant (e.g., `SOL_USD_FALLBACK_PRICE` from config/constants).  
2. Continue to apply `JITO_MAX_TIP_PCT` using this fallback to bound tip size; log when fallback pricing is used for observability.  
3. Treat the fallback value as an operational parameter that can be updated as market conditions change.

**Consequences:**

- Positive: Tip strategy remains defined even under oracle outages; prevents tip calculations from failing closed; keeps caps within a predictable range.  
- Negative: Fallback price can diverge from reality, leading to over- or under-capping; requires occasional review and adjustment; not suitable as a long-term primary price source.
