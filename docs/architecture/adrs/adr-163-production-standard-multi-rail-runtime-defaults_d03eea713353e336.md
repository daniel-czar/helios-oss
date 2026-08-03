---
id: d03eea713353e336
kind: adr
title: "ADR-163: Production-Standard Multi-Rail Runtime Defaults"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 163
decision_status: accepted
summary: "ADR-163 — Production-Standard Multi-Rail Runtime Defaults. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-163: Production-Standard Multi-Rail Runtime Defaults

**Status:** Accepted

**Context:** WS1 market-data parity and WS2 settlement support now make `USDC`, `USD1`, and `WSOL` a coherent end-to-end live surface: discovery, oracle/reference handling, `PriceResolver`, prediction eligibility, trading, recovery, maintenance, and observability all support that chain. Keeping this posture as a collection of local env overrides leaves the production contract implicit and invites drift, especially around `SWAP_PROVIDER`, settlement enablement, quote-monitor allow-lists, and stable-bucket allocation. We needed the intended live posture to live in code defaults rather than in ad hoc environment tuning.

**Decision:** Define the production-standard runtime defaults as:

1. **Execution path:** `SWAP_PROVIDER=direct` is the canonical execution path, with `JUP_PROVIDER=QNODE_V6_PUBLIC` as the validated aggregated backend used where direct builders are not the active path (for example maintenance or non-direct directions).
2. **Enabled rails:** `ENABLE_SOL_INPUT=true` and `ENABLE_USD1_SETTLEMENT=true` are the default live posture.
3. **Stable bucket:** Default stable allocation is split evenly, `USDC=0.50` and `USD1=0.50`.
4. **Live quote universe:** The default trade/discovery/monitor quote universe is `USDC + WSOL + USD1`, not the broader historical base-currency set.
5. **Safe contraction:** If operators explicitly disable `SOL` or `USD1`, the default quote universe and default stable-bucket posture must contract with the enabled rails, and contradictory explicit quote overrides should fail fast rather than leaving pools discoverable but not truly tradeable.
6. **Config source of truth:** Treat repo defaults as the canonical production posture; `.env` should not silently restate those defaults unless an operator is intentionally overriding them.

**Consequences:**

- **Positive:** The documented runtime contract now matches the intended live deployment posture. Discovery, prediction, trading, recovery, and maintenance align by default around the same three-mint universe, and the system avoids hidden discoverable-but-not-tradeable seams when a rail is disabled.
- **Negative:** `USDT` and other broader historical base-currency tokens are no longer part of the default live universe, so any runtime that wants them must opt in explicitly. Override combinations are now stricter: disabling `SOL` or `USD1` can intentionally narrow coverage or raise validation errors if stale env settings contradict the enabled-rail contract.
