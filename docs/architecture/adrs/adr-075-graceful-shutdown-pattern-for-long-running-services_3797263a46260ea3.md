---
id: 3797263a46260ea3
kind: adr
title: "ADR-075: Graceful Shutdown Pattern for Long-Running Services"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 75
decision_status: accepted
summary: "ADR-075 — Graceful Shutdown Pattern for Long-Running Services. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-075: Graceful Shutdown Pattern for Long-Running Services

From HELIOS-114 - This introduces a significant architectural pattern for service lifecycle management:

**Status:** Accepted

**Context:** Long-running services ignored termination signals, preventing clean deployments and causing resource leaks during container orchestration.

**Decision:** Implement shutdown event propagation pattern:

1. Create shutdown event shared across all worker tasks
2. Workers check event and use interruptible sleeps via `asyncio.wait_for`
3. Apply 10-second grace period before forced cancellation
4. Ensure cleanup methods called during shutdown sequence

**Consequences:**

- **Positive:** Clean deployments without data corruption. Proper resource cleanup. Container orchestration compatibility.
- **Negative:** Added complexity to worker loops. Must handle partial batch processing.
