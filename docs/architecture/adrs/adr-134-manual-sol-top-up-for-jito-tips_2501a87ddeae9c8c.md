---
id: 2501a87ddeae9c8c
kind: adr
title: "ADR-134: Manual SOL Top-Up for Jito Tips"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 134
decision_status: accepted
summary: "ADR-134 — Manual SOL Top-Up for Jito Tips. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-134: Manual SOL Top-Up for Jito Tips

**Status:** Accepted

**Context:** Per ADR-056, the trading wallet is USDC-only for simplicity in accounting and P&L. Jito tips, however, require native SOL. Automating USDC→SOL conversions inside the trading wallet would complicate the strategy and financial tracking.

**Decision:** Keep the trading wallet USDC-focused and rely on manual SOL top-ups for Jito tips.

1. Maintain a small SOL buffer (operational guideline: ~2 SOL) in the trading wallet, topped up manually from a separate account when it drops below a configured threshold.  
2. Do not implement automatic conversion between USDC and SOL for tip funding; keep tip consumption clearly separated from strategy capital.  
3. Document SOL buffer expectations and monitoring practices as part of operational runbooks and dashboards.

**Consequences:**

- Positive: Preserves USDC-only strategy semantics; avoids additional swap logic and risk in the trading wallet; keeps accounting straightforward.  
- Negative: Requires human-in-the-loop monitoring and manual transfers; risk of tip-related failures or degraded inclusion if SOL buffer is accidentally depleted; not suitable for fully hands-off operation without additional tooling.
