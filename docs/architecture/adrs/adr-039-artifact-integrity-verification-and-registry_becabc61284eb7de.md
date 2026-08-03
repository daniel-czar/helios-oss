---
id: becabc61284eb7de
kind: adr
title: "ADR-039: Artifact Integrity Verification and Registry"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 39
decision_status: accepted
summary: "ADR-039 — Artifact Integrity Verification and Registry. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-039: Artifact Integrity Verification and Registry

**Status:** Accepted

**Context:** Production system must ensure only validated, untampered ML model artifacts are loaded at runtime.

**Decision:** Implement database-backed artifact registry with verification:

1. **Model Registry Table:** Stores artifact name, version, file path, SHA-256 checksum.
2. **ModelLoader Class:** Verifies path and checksum match registry before loading.
3. **Failure Mode:** Immediate failure with ModelIntegrityError if verification fails.
4. **Single Source:** Dedicated script manages training, saving, and registration.

**Consequences:**

- **Positive:** Prevents incorrect artifact deployment. Clear audit trail. Deterministic reproducibility.
- **Negative:** Additional registry maintenance. Slight startup overhead for verification.
