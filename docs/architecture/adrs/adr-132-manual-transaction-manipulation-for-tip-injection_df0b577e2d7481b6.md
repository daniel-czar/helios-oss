---
id: df0b577e2d7481b6
kind: adr
title: "ADR-132: Manual Transaction Manipulation for Tip Injection"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 132
decision_status: accepted
summary: "ADR-132 — Manual Transaction Manipulation for Tip Injection. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-132: Manual Transaction Manipulation for Tip Injection

**Status:** Accepted

**Context:** Helius Sender can auto-inject tip instructions, but we want explicit control over tip amount, timing, and recipient selection, and we need to operate on Jupiter-provided VersionedTransactions that rely on address lookup tables (ALTs).

**Decision:** Perform manual transaction manipulation (ALT resolution, instruction decompilation, tip injection, recompilation) in a dedicated sender module.

1. Deserialize the Jupiter swap transaction (base64) into a `VersionedTransaction`, extract `MessageV0`, and parse ALT keys from the message header.  
2. Fetch ALT accounts via RPC (`getMultipleAccounts`), construct `AddressLookupTableAccount` objects, and decompile the message into `TransactionInstruction` objects.  
3. Append a `SystemProgram.transfer` tip instruction targeting a randomly selected Jito tip account, then recompile back into a `VersionedTransaction` and submit via Helius Sender.

**Consequences:**

- Positive: Full control over tip amount and distribution across Jito tip accounts; transparent behavior for debugging and auditing; can enforce transaction size constraints before submission.  
- Negative: More code to maintain (sensitive to `MessageV0`/ALT format changes); requires careful handling of transaction size limits; debugging binary layout issues is non-trivial.
