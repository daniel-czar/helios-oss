---
id: e6060ed5ed0b5015
kind: adr
title: "ADR-076: Provisional Position Creation for Incomplete Receipts"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 76
decision_status: accepted
summary: "ADR-076 — Provisional Position Creation for Incomplete Receipts. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-076: Provisional Position Creation for Incomplete Receipts

From HELIOS-115 - This establishes a critical financial integrity pattern:

**Status:** Accepted

**Context:** Trade execution could succeed on-chain but fail to create position records when receipt parsing failed, creating untraceable phantom tokens in wallet.

**Decision:** Always create provisional position when trade executes:

1. Create position record even with incomplete receipt data
2. Use reserved amount as fallback entry price
3. Flag position for manual reconciliation
4. Never refund capital when tokens exist on-chain

**Consequences:**

- **Positive:** Guarantees every executed trade has trackable position. Preserves financial consistency. Enables manual recovery.
- **Negative:** Requires manual reconciliation process. Provisional data may need correction.
