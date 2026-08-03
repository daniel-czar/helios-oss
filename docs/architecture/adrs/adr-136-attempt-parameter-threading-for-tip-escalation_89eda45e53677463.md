---
id: 89eda45e53677463
kind: adr
title: "ADR-136: Attempt Parameter Threading for Tip Escalation"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 136
decision_status: accepted
summary: "ADR-136 — Attempt Parameter Threading for Tip Escalation. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-136: Attempt Parameter Threading for Tip Escalation

**Status:** Accepted

**Context:** Slippage retries already exist in the executor to improve execution success under volatile conditions. Jito tip escalation should align with these retries so that later attempts can pay higher tips when necessary.

**Decision:** Thread an `attempt` parameter from the slippage retry loop through to the Jito tip strategy and sender integration.

1. Extend the `TradeExecutionHandler` retry loop to pass `attempt` into executor methods (buy/sell) and ultimately into `_send_and_confirm_transaction`.  
2. Map `attempt` indices to entries in `JITO_TIP_PERCENTILES`, with any attempts beyond the list reusing the last configured percentile.  
3. Keep default `attempt=0` for call sites that do not participate in the retry loop to preserve backwards compatibility.

**Consequences:**

- Positive: Tip escalation is deterministic and aligned with existing retry behavior; makes reasoning about cost vs urgency straightforward; configuration is centralized via percentiles.  
- Negative: Slightly tighter coupling between retry logic and tip strategy; additional parameter plumbing increases function signatures and test surface.
