---
id: 51ad8d8b9ae1cf42
alias: "faculty hockey glass cupboard brother patient"
kind: adr
title: "ADR-166: Frozen T2 Frontier Runtime Family Coexisting with XGB-040"
created: 2026-05-04
updated: 2026-05-11
domain: technical
subsystem: prediction_and_models
doc_role: reference
canon_status: mixed
doc_status: final
decision_number: 166
decision_status: accepted
summary: "ADR-166 — Frozen T2 Frontier Runtime Family Coexisting with XGB-040. Runtime-family selector lineage; decision_funnel_v1 adds the next scaffold family."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: cb98a884e28b374d
    note: "Decision funnel v1 current posture"
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-166: Frozen T2 Frontier Runtime Family Coexisting with XGB-040

**Status:** Accepted

**Posture note (2026-05-11):** The runtime-family selector idea remains active, but the two-family XGB/T2 framing is no longer the whole current story. The `decision_funnel_v1` scaffold adds a third explicit family and production activation remains blocked until promoted funnel artifacts and verifier proof exist. Do not read this ADR as saying XGB-040 is currently making live trading decisions.

**Context:** ADR-164 froze the XGB `040` raw-threshold lane as the repo-declared canonical promotion contract. A second runtime family — the Frozen T+2 binary contract used by the PumpSwap T+2min iteration — needed to be runnable in production for the next promotion lane without overwriting the canonical XGB-040 path. Without an explicit family selector, the only way to run T2 in production was to swap the artifact in place and silently change runtime semantics, which would defeat ADR-164's "one internally consistent promotion target" guarantee.

**Decision:** Define two named runtime families that the prediction service can switch between via configuration:

1. **Family selector:** `FRONTIER_RUNTIME_FAMILY` is the new contract surface. Allowed values are `legacy_prediction_set` (the ADR-164 XGB-040 lane) and `frozen_t2_binary` (the new Frozen T+2 binary lane).
2. **Constants:** `helios/utils/frontier_runtime_contract.py` exports `LEGACY_PREDICTION_SET_RUNTIME_FAMILY` and `FROZEN_T2_BINARY_RUNTIME_FAMILY` as the canonical strings.
3. **Metadata sidecar contract:** The Frozen T2 family loads its decision contract from a JSON metadata sidecar at `FRONTIER_RUNTIME_METADATA_PATH`, exposing `model_id`, `cutoff_minutes`, `feature_cols`, named production thresholds (`entry_liq_min_usd`, `decision_threshold_p`, `training_threshold_x`, `production_sell_threshold_x`), and `production_max_hold_minutes`.
4. **Repo-default unchanged:** `legacy_prediction_set` remains the repo-default and ADR-164 still owns the canonical promotion contract. Frozen T2 is the staged sibling that ADR-164 already foresaw, not a replacement.

**Consequences:**

- **Positive:** Production can run XGB-040 or Frozen T2 by configuration alone, without artifact swaps. The metadata sidecar gives the T2 family a typed, auditable decision contract that mirrors the explicit thresholds the XGB lane already enforces.
- **Negative:** The prediction service now has two runtime contracts to keep tested and observable. Family-conditional code (preflight checks, metric labels, trade-engine assumptions) must be precise about which family is active rather than assuming a single runtime shape.
