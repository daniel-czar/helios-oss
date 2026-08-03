---
id: c96e2611d22f4ab1
kind: adr
title: "ADR-126: Multi‑AMM Decoder Registry & Program‑Centric Discovery"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pipeline_and_discovery
doc_role: reference
canon_status: current
doc_status: final
decision_number: 126
decision_status: accepted
summary: "ADR-126 — Multi‑AMM Decoder Registry & Program‑Centric Discovery. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-126: Multi‑AMM Decoder Registry & Program‑Centric Discovery

**Status:** Accepted

**Context:** The pipeline previously focused on Raydium decoders. We need an AMM‑agnostic design that routes decoding by program ID, supports new protocols (e.g., Pump.fun, Meteora), avoids hardcoded orientation assumptions, and minimizes risk from account reallocations.

**Decision:** Introduce a program→decoder registry in SnapshotStage and extend program‑centric discovery flags.

1. Registry maps program IDs to a `state_decoder` and kind (AMM/CLMM). Initial entries: Raydium V4 (AMM), Raydium CLMM, Meteora DAMM v2, Pump.fun AMM.
2. Pair‑agnostic orientation: decoders expose base/quote mints; SnapshotStage applies a mint‑based guard to swap vaults when decoder orientation inverts discovered token1/token2.
3. Bounds‑checked decoding: pubkey reads are guarded; anchors reside in a stable region for Pump.fun (mints @ 43/75; vaults @ 139/171) and survive early reallocation (244→301 bytes).
4. Config & defaults: add `ENABLE_DISCOVERY_PUMPSWAP_AMM` and `PUMPSWAP_AMM_PROGRAM` (defaults to canonical mainnet via constants). Discovery helper appends enabled programs after base58 validation.

**Consequences:**

- Positive: Protocol‑agnostic extensibility; safer decoding via guardrails; simpler enablement via flags and defaults; avoids wSOL hard‑assumptions; compatible with Token‑2022 vaults.
- Negative: Slightly more wiring/complexity; future decoders must document anchors and orientation; fee behavior remains protocol‑specific and is handled separately.
