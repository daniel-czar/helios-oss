---
id: 8323b1c3d7d7690f
kind: adr
title: "ADR-144: Validation Harness Time Guard Bypass Strategy"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: safety_and_quality_controls
doc_role: reference
canon_status: current
doc_status: final
decision_number: 144
decision_status: accepted
summary: "ADR-144 — Validation Harness Time Guard Bypass Strategy. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-144: Validation Harness Time Guard Bypass Strategy

**Status:** Accepted

**Context:** The validation harness runs historical blockchain data through the full pipeline (backfill → prediction → trading) to validate system behavior. However, production code has time-based guards:
- Prediction candidate queries filter by `created_time` relative to NOW()
- Trading engine rejects liquidity data older than freshness threshold
- Price monitor skips stale price data

Historical pools fail these guards since their timestamps are days/weeks old. Two options exist: (1) manipulate timestamps to appear recent, or (2) bypass guards via config flags.

**Decision:** Use explicit bypass flags rather than timestamp manipulation:

1. Master flag `VALIDATION_HARNESS_MODE` (default: false) enables all bypasses
2. Individual flags (`SKIP_PREDICTION_TIME_WINDOW`, `SKIP_LIQUIDITY_FRESHNESS_CHECK`, `SKIP_PRICE_FRESHNESS_CHECK`) allow granular control
3. Four surgical bypass conditionals in: `prediction.py` (2), `engine.py` (1), `monitor.py` (1)
4. Warning logged when harness mode enabled

**Consequences:**

- **Positive:** Audit trail preserved (timestamps match blockchain reality), explicit and self-documenting code, localized changes (4 locations), safe default (flags off), no drift risk from manipulation logic
- **Negative:** Doesn't test time-based worker discovery (acceptable; covered by unit tests), requires explicit env var to enable
