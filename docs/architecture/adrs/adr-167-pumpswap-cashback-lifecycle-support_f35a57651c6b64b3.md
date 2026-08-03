---
id: f35a57651c6b64b3
kind: adr
title: "ADR-167: Pumpswap Cashback Lifecycle Support"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 167
decision_status: accepted
summary: "ADR-167 — Pumpswap Cashback Lifecycle Support. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-167: Pumpswap Cashback Lifecycle Support

**Status:** Accepted

**Context:** PumpSwap introduced a per-coin "cashback-enabled" mode in which a portion of trading fees is returned to traders via an opt-in claim flow. Without cashback support, Helios either left rebates unclaimed or — worse — submitted swaps whose fixed account list happened to ignore optional cashback metas, causing transient transaction failures on cashback-enabled pools as the program rolled out. Earlier direct-swap builders also assumed cashback account reads were optional and best-effort, which silently degraded execution quality on pools whose cashback state was ambiguous.

**Decision:** Make cashback a first-class part of the PumpSwap direct-swap lifecycle and fail-closed on ambiguity:

1. **Discriminators:** `helios/trading/direct_swap/builders/pumpswap.py` exports `BUY_EXACT_QUOTE_IN_DISCRIMINATOR` (the current buy entrypoint), `SELL_DISCRIMINATOR`, `INIT_USER_VOLUME_ACCUMULATOR_DISCRIMINATOR`, and `CLAIM_CASHBACK_DISCRIMINATOR` as the canonical instruction surface.
2. **Account contract:** Buy and sell instructions include the protocol fee account (`PUMP_FEE_PROGRAM_ID`) and, for cashback-enabled coins, an optional remaining-account meta following the existing 21- or 23-account fixed layout.
3. **Cashback claim path:** A separate claim instruction uses `CLAIM_CASHBACK_DISCRIMINATOR` to recover earned cashback into the trading wallet outside the buy/sell hot path.
4. **Fail-closed reads:** Pumpswap cashback account reads must fail closed on ambiguity rather than proceeding with stale or partial state. Aligned cashback account state is a precondition for both cashback claims and any execution-path decision that depends on cashback metadata.

**Consequences:**

- **Positive:** Cashback-enabled coins execute cleanly, claim flow recovers earned rebates instead of leaving them unclaimed, and the direct-swap path no longer silently degrades on ambiguous account state.
- **Negative:** The PumpSwap builder now carries more state than the other direct-swap builders, and trading-side recovery code must handle cashback as an extra correctness dimension. Adding a new direct-swap protocol no longer means "match the simplest builder" — it means deciding whether cashback-style optional account flows apply.
