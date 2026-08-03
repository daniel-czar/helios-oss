---
id: 1743b17884c16162
kind: adr
title: "ADR-146: Canonical Live S1 Contract"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: reference
canon_status: historical
doc_status: final
decision_number: 146
decision_status: accepted
summary: "ADR-146 — Canonical Live S1 Contract. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-146: Canonical Live S1 Contract

**Status:** Accepted

**Context:** Older ADRs, runtime docs, and research outputs described overlapping slices of the buy threshold, conformal wrapper, sell policy, and liquidity gate. After the April 2026 runtime bridge and reconciliation pass, the system needed one explicit ADR-level statement of the live contract that code, artifacts, deployment, and tracked decision docs all agree on.

**Decision:** Define the canonical live S1 contract as:

1. **Underlying buy lineage:** Preserve the no-FAISS `lgbm_buy_alt_v1` family as the selected underlying BUY model lineage; raw `0.52` remains the research anchor, not the live gate.
2. **Live entry rule:** Buy eligibility requires `prediction_set == [1]` and `entry_liquidity_usd >= 5000`.
3. **Conformal ambiguity rule:** Ambiguous `[0, 1]` prediction sets are explicit non-buy outcomes.
4. **Live exit rule:** New live positions use direct rules-only `2x + 6h`.
5. **Trading interpretation:** Trading does not add a second probability gate on top of the singleton conformal rule.

**Consequences:**

- **Positive:** One live contract now spans docs, artifacts, config defaults, and trading behavior. Removes ambiguity about whether raw threshold `0.52`, conformal membership, or sell-side `4x + 6h` still define production.
- **Negative:** Historical shorthand such as “buy model at `0.52`” is no longer sufficient to describe live behavior. Compatibility and research paths must be named explicitly to avoid drift.
