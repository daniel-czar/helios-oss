---
id: 473b829fc5a35a91
kind: adr
title: "ADR-168: Multi-Level RPC Failover for Trading Reads"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: trading_and_execution
doc_role: reference
canon_status: current
doc_status: final
decision_number: 168
decision_status: accepted
summary: "ADR-168 — Multi-Level RPC Failover for Trading Reads. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-168: Multi-Level RPC Failover for Trading Reads

**Status:** Accepted

**Context:** The trading service originally trusted a single Helius endpoint for wallet reads, post-send signature verification, oracle bootstrap, and recovery lookups. Single-endpoint outages or transient pacing errors caused startup failures, claim-recovery stalls, and ambiguous post-send state. ADR-081 established Helius as the primary RPC provider for the pipeline, but it did not extend to the trading layer's read surface, where read failures map directly to capital-at-risk decisions.

**Decision:** Promote trading-side RPC reads to a per-read failover posture across configured endpoints, with explicit startup-phase verification:

1. **Per-read failover:** Trading-side RPC pools attempt the next configured endpoint on transient failure rather than treating one endpoint as authoritative. Helius pacing errors are explicitly retryable, with bounded budgets.
2. **Startup signature verification:** Startup signature-verification reads fail over across endpoints rather than aborting the service if the primary is degraded.
3. **Wallet read failover:** Wallet-cache RPC reads use the same per-read failover pattern, so balance and ATA state stay live even when one endpoint is paced.
4. **Shared SOL/USD oracle bootstrap:** Oracle bootstrap and the SOL/USD reference feed are shared across services through a single hardened read path, so the oracle does not separately race RPC outages per service.
5. **Recovery fallback:** The Render trading service binds `HELIUS_API_KEY` so the recovery manager can read state through the canonical RPC even when the wallet-side endpoint is unavailable.

**Consequences:**

- **Positive:** Startup, claim recovery, and post-send reconciliation tolerate transient endpoint outages without manual operator intervention. Capital-at-risk decisions stop depending on a single endpoint's availability window.
- **Negative:** The trading service now depends on multiple RPC endpoints being configured and reachable. Misconfigured endpoint lists can mask single-endpoint failures, so observability around per-endpoint health and per-read failover counts must stay maintained.
