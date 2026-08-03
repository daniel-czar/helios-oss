---
id: aff3887e4d563b1b
kind: adr
title: "ADR-160: Reserve-Based Pricing for price_per_token"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
doc_status: final
decision_number: 160
decision_status: accepted
previous_decision_numbers: ["ADR-139"]
summary: "ADR-160 — Reserve-Based Pricing for price_per_token. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-160: Reserve-Based Pricing for price_per_token

**Status:** Accepted

**Context:** The `price_per_token` field in `swap_transactions` can be calculated two ways:
1. **Trade-ratio:** `quote_amount / base_amount` — what the trader actually paid/received
2. **Reserve-based:** `quote_reserves / base_reserves` — the pool's marginal price post-swap

These diverge due to slippage, fees, and trade size. For ML feature engineering, we need a consistent semantic choice.

**Decision:** Use reserve-based pricing for `price_per_token`.

1. Calculate as `pool_pc_after / pool_coin_after` (adjusted for decimals) from post-swap reserves
2. This reflects the pool's instantaneous state, not individual trade execution quality
3. Produces smoother time series suitable for ML features predicting pool behavior
4. Aligns with the system's focus on pool dynamics rather than trade-level optimization

**Consequences:**

- Positive: Consistent across trade sizes (no slippage noise). Smoother time series for ML. Answers "what's the pool's price?" not "was this trade good?"
- Negative: Doesn't reflect actual execution prices. Small trades may show prices that differ from what traders experienced. Requires valid reserves data (handled by V4 reserves fix via postTokenBalances).
