---
id: 5f325f8408155d57
kind: adr
title: "ADR-068: Permanent Failure Classification"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: observability_and_operations
doc_role: reference
canon_status: current
doc_status: final
decision_number: 68
decision_status: accepted
summary: "ADR-068 — Permanent Failure Classification. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-068: Permanent Failure Classification

**Status:** Accepted

**Context:** The trading system was retrying operations that were guaranteed to fail (e.g., program errors, dust trades), wasting resources and complicating error analysis.

**Decision:** Classify failures into transient vs permanent categories:

1. **Permanent Failures:** `PermanentProgramError` (6014, 6008), `DustTradeError` - never retry.
2. **Automatic Capital Refund:** Reserved capital automatically returned on permanent failures.
3. **Reason Tracking:** Store specific failure reason (e.g., 'dust_guard', 'program_error_6014').
4. **Different Log Levels:** Warnings for permanent errors, info for expected failures.

**Consequences:**

- **Positive:** Prevents wasting resources on doomed operations. Clear audit trail. Automatic capital recovery.
- **Negative:** Must maintain error classification. Risk of misclassifying transient errors as permanent.
