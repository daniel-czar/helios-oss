---
id: 71c21caeb3fb18c5
kind: adr
title: "ADR-061: Progressive Slippage Escalation for Volatile Markets"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 61
decision_status: accepted
summary: "ADR-061 — Progressive Slippage Escalation for Volatile Markets. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-061: Progressive Slippage Escalation for Volatile Markets

**Status:** Accepted

**Context:** Trading in volatile memecoin markets often results in slippage errors (6001/6017) even with reasonable initial tolerances. A single fixed slippage value was causing many failed trades that could have succeeded with slightly higher tolerance.

**Decision:** Implement intelligent slippage retry with progressive escalation:

1. **Error Classification:** Distinguish between `SlippageOnchainError` (retryable) and `PermanentProgramError` (non-retryable).
2. **Progressive Escalation:** Start with base slippage, increase by configured step on each retry up to a ceiling.
3. **Worker-Level Implementation:** Retry logic lives in TradingWorker Phase 2 (outside database transactions).
4. **Configurable Parameters:** All values (base, step, ceiling, max attempts) are configurable via environment variables.

**Consequences:**

- **Positive:** Significantly reduces failed trades in volatile conditions. Trades that would fail at conservative slippage can succeed with acceptable higher tolerances.
- **Negative:** May result in worse execution prices during retries. Adds execution time for failed attempts.
