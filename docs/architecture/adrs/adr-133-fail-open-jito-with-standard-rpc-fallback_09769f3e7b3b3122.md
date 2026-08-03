---
id: 09769f3e7b3b3122
kind: adr
title: "ADR-133: Fail-Open Jito with Standard RPC Fallback"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 133
decision_status: accepted
summary: "ADR-133 — Fail-Open Jito with Standard RPC Fallback. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-133: Fail-Open Jito with Standard RPC Fallback

**Status:** Accepted

**Context:** MEV protection is desirable but must never cause trades to fail outright. Jito components (tip oracle, sender, ALT fetch) introduce new failure modes that must be contained without impacting core execution reliability.

**Decision:** Treat Jito as an optional enhancement that fails open to the existing standard RPC path, with a scoped disablement on error.

1. Wrap Jito execution in a `JitoExecutorIntegration` that returns `(signature, tip_paid)` or raises a Jito-specific exception on failure.  
2. On any Jito component failure (tip oracle, transaction manipulation, Sender submission), log the error, disable Jito for the lifetime of the executor instance, and fall through to the existing standard RPC submission path.  
3. Keep the confirmation loop shared between Jito and non-Jito paths to preserve existing inclusion and timeout behavior.

**Consequences:**

- Positive: Jito issues cannot block trade execution; behavior degrades gracefully to the proven legacy path; operationally simple rollback (disable flag or restart executor).  
- Negative: A single Jito failure disables MEV protection for the process lifetime until restart; transient issues may have longer-than-necessary impact; observability must clearly distinguish Jito vs non-Jito executions.
