---
id: 950deea23d29cdc6
kind: adr
title: "ADR-070: Stop-Loss Deprecation for Memecoins"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 70
decision_status: accepted
summary: "ADR-070 — Stop-Loss Deprecation for Memecoins. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-070: Stop-Loss Deprecation for Memecoins

**Status:** Narrowed. The strategic intent survives, but the canonical live mechanism is `ENABLE_STOP_LOSS_EXITS=false` rather than relying on `STOP_LOSS_PCT=1.00`; see ADR-148.

**Reconciliation note (2026-04-13):** Stop-loss remains a retained overlay capability, not part of the canonical direct S1 live contract. Current live behavior disables stop-loss exits explicitly and leaves the code path available only for deliberate operator re-enablement.

**Context:** Traditional stop-loss strategies were triggering frequently due to the extreme volatility of memecoins. Drawdowns of 50%+ are normal before recovery, making fixed stop-losses counterproductive.

**Decision:** Effectively disable stop-losses while retaining implementation:

1. **Set `STOP_LOSS_PCT` to 1.00:** This prevents any stop-loss triggers.
2. **Extensive Documentation:** Add warnings about never using 0.0 (instant sells).
3. **Retain Implementation:** Keep code for potential future use with less volatile assets.
4. **Configuration Warnings:** Document safe ranges (0.50-0.99) for future reference.

**Consequences:**

- **Positive:** Prevents premature exits in volatile markets. Allows positions to recover from normal drawdowns.
- **Negative:** No downside protection. Positions can go to zero. Requires other risk management methods.
