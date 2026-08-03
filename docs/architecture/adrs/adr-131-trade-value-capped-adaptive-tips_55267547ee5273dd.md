---
id: 55267547ee5273dd
kind: adr
title: "ADR-131: Trade-Value-Capped Adaptive Tips"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 131
decision_status: accepted
summary: "ADR-131 — Trade-Value-Capped Adaptive Tips. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-131: Trade-Value-Capped Adaptive Tips

**Status:** Accepted

**Context:** We need to pay sufficient Jito tips to achieve reliable inclusion while controlling cost, especially for larger trades. Tip levels should adapt with retry attempts and scale with trade size, without unbounded growth.

**Decision:** Calculate Jito tips as a capped percentage of trade value with an adaptive percentile schedule across retries.

1. Use a configurable escalation schedule of tip percentiles per attempt (default: `p50,p50,p75,p95` via `JITO_TIP_PERCENTILES`), sourced from a cached Jito tip floor API.  
2. Cap the tip at a configurable fraction of trade value (default 5% via `JITO_MAX_TIP_PCT`) to prevent overpaying on large trades; enforce a minimum floor (default 10,000 lamports) to avoid very low tips.  
3. Cache tip floors with a short TTL (default 30s via `JITO_TIP_CACHE_TTL_SECONDS`) and fall back to conservative hardcoded values when the API is unavailable.

**Consequences:**

- Positive: Tips naturally scale with trade size and urgency; escalation aligns with slippage retries; prevents pathological over-tipping; resilient to temporary oracle failures.  
- Negative: Small trades may occasionally under-tip relative to percentile if capped by floors; caps may limit inclusion probability in extreme congestion; relies on a reasonably accurate SOL/USD price for trade value estimation.
