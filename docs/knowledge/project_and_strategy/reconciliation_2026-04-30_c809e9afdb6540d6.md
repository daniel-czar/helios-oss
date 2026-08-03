---
id: c809e9afdb6540d6
kind: note
title: "Reconciliation Note — 2026-04-30 (post-v0.10.0 capability wave)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: project_and_strategy
doc_role: concept
canon_status: historical
doc_status: final
summary: "Snapshot of the post-v0.10.0 capability wave reconciliation: the canonical S1 contract was unchanged; ADR-165..169 added five new decisions on top."
tags: [reconciliation, adr, strategy, v0_10_0, helios]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---

# Reconciliation Note — 2026-04-30 (post-`v0.10.0` capability wave)

> **Snapshot.** This page records a specific reconciliation pass between the ADR ledger and code/strategy state, performed on 2026-04-30. It is `canon_status: historical` because it describes what was true *at that moment* — not the ongoing canon. For today's contract, see the [ADR README](../../architecture/adrs/README.md) (which inherits the original ADR ledger id `4e1579c664b94791`).

## What this pass captured

The post-`v0.10.0` capability wave: 80 commits between the `v0.10.0` tag on `2026-04-22` and the `2026-04-30` reconciliation cut.

The canonical S1 contract from [ADR-164](../../architecture/adrs/adr-164-repo-declared-xgb-promotion-contract_e24486da7c8e3e9c.md) was **unchanged** by this pass:

- Frozen no-FAISS XGB `040`.
- Singleton raw-threshold gate.
- `prediction_set == [1]` plus `entry_liquidity_usd >= 5000`.
- Direct `4x + 6h` exits.

## Decisions recorded by this pass

ADR-165 through ADR-169 record the post-`v0.10.0` decisions whose rationale is not derivable from the prior ledger:

- **[ADR-165](../../architecture/adrs/adr-165-scam-gate-as-pre-execution-predicate-layer_88cff5f0df2db3f2.md)** — Scam Gate as Pre-Execution Predicate Layer.
- **[ADR-166](../../architecture/adrs/adr-166-frozen-t2-frontier-runtime-family-coexisting-with-xgb-040_51ad8d8b9ae1cf42.md)** — Frozen T2 Frontier Runtime Family Coexisting with XGB-040.
- **[ADR-167](../../architecture/adrs/adr-167-pumpswap-cashback-lifecycle-support_f35a57651c6b64b3.md)** — Pumpswap Cashback Lifecycle Support.
- **[ADR-168](../../architecture/adrs/adr-168-multi-level-rpc-failover-for-trading-reads_473b829fc5a35a91.md)** — Multi-Level RPC Failover for Trading Reads.
- **[ADR-169](../../architecture/adrs/adr-169-model-observatory-as-first-class-local-operator-surface_a9769d2cc86e21d7.md)** — Model Observatory as First-Class Local Operator Surface.

The private chronological release ledger, including the `v0.11.0` line, is not
included in this reference release.
