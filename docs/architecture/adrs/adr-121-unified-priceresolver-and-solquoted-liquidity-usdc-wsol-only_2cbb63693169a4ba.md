---
id: 2cbb63693169a4ba
kind: adr
title: "ADR-121: Unified PriceResolver and SOL‑quoted Liquidity (USDC/WSOL only)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: pricing_and_liquidity
doc_role: reference
canon_status: current
doc_status: final
decision_number: 121
decision_status: accepted
summary: "ADR-121 — Unified PriceResolver and SOL‑quoted Liquidity (USDC/WSOL only). Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-121: Unified PriceResolver and SOL‑quoted Liquidity (USDC/WSOL only)

**Status:** Accepted  
**Context:** With token_timeseries being deprecated, price derivation and SOL‑quoted liquidity valuation were fragmented across layers: Trading performed ad‑hoc pool‑based pricing while the RPC pipeline only populated `liquidity_usd` for USDC‑quoted pools (WSOL left NULL). This created inconsistency risks (training/serving skew) and duplicated logic.  
**Decision:** Introduce a unified PriceResolver abstraction that derives token USD prices from `pool_timeseries` for an allowlist of quotes (USDC, WSOL). Share a pure calculation helper with the RPC orchestrator for computing SOL‑quoted `liquidity_usd` on a best‑effort basis (using canary/best‑effort SOL/USD). Do not change schema; rely on existing raw reserves and authoritative `tokens.decimals`. Enforce a default freshness TTL aligned with Trading’s staleness threshold to avoid skew. Scope limited to Raydium AMM (V4).  
**Consequences:**

* Positive: One source of truth for pool‑based price derivation; reduced duplication; improved testability (orientation, TTL, WSOL conversion); consistent semantics across Trading and RPC pipeline; no DB migrations.  
* Negative: SOL‑quoted liquidity population depends on availability of a fresh canary/best‑effort SOL price at ingestion; otherwise remains NULL (raw reserves retained for recomputation). Resolver returns None for unsupported quotes and stale data, which can reduce coverage but avoids mispricing.  

References: Spec “Unified Pricing & Liquidity”, Implementation Plan “Unified Pricing”, Proto/Impl “PriceResolver”, and KB “Persist Mint Decimals in RPC Pipeline”.
