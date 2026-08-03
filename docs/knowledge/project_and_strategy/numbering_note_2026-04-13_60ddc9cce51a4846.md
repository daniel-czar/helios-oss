---
id: 60ddc9cce51a4846
kind: note
title: "Numbering Note — 2026-04-13 (ADR renumbering pass)"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: project_and_strategy
doc_role: concept
canon_status: historical
doc_status: final
summary: "Snapshot of the 2026-04-13 ADR renumbering pass: the token-age block (113-122) was renumbered to 150-159 and the standalone reserve-based pricing decision (139) was renumbered to 160."
tags: [reconciliation, adr, renumbering, helios]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index) — renumbering data also encoded as previous_decision_numbers on each renumbered per-ADR file"
---

# Numbering Note — 2026-04-13 (ADR renumbering pass)

> **Snapshot.** This page records the rationale and full mapping of the
> 2026-04-13 ADR renumbering pass. It is `canon_status: historical` because it
> describes a specific past pass. The structured equivalent lives in the
> `previous_decision_numbers` frontmatter field on each renumbered ADR. The
> private ADR-ledger implementation workbench is not included in this reference
> release.

## What this pass did

The ledger previously contained duplicate ids for `ADR-113`, `ADR-121`, and `ADR-139`. Two renumbering moves resolved the duplicates:

- The token-age RPC block was renumbered from `ADR-113` through `ADR-122` to `ADR-150` through `ADR-159`.
- The standalone reserve-based `price_per_token` decision was renumbered from `ADR-139` to `ADR-160`.

The later current-state ids (`ADR-113` for uncertain price data, `ADR-121` for unified pricing/liquidity, and `ADR-139` through `ADR-145` for coordinated launch detection / validation) were left stable to minimise downstream churn.

This means **ADR-120 and ADR-122 are intentional gaps in the current numbering** — those numbers were renumbered to ADR-157 and ADR-159 respectively, and the originals are preserved on the moved files via the `previous_decision_numbers` frontmatter field.

## Renumbered ADR Map

| Old id | New id | Title |
| --- | --- | --- |
| `ADR-113` | [`ADR-150`](../../architecture/adrs/adr-150-token-age-via-first-supply-issuance_55ae7dce68315691.md) | Token Age via First Supply Issuance |
| `ADR-114` | [`ADR-151`](../../architecture/adrs/adr-151-nonblocking-age-verification-with-inactive-gating_db374d7989c21eb5.md) | Non-Blocking Age Verification with INACTIVE Gating |
| `ADR-115` | [`ADR-152`](../../architecture/adrs/adr-152-ttlbased-retry-strategy-via-pipeline-state_5588838202c518e4.md) | TTL-Based Retry Strategy via `pipeline_state` |
| `ADR-116` | [`ADR-153`](../../architecture/adrs/adr-153-fivetier-token-age-classification_6f5d3cff1cc3e910.md) | Five-Tier Token Age Classification |
| `ADR-117` | [`ADR-154`](../../architecture/adrs/adr-154-pagination-cap-with-heuristic-classification_4b58dd7b64a9b981.md) | Pagination Cap with Heuristic Classification |
| `ADR-118` | [`ADR-155`](../../architecture/adrs/adr-155-permint-deduplication-via-futures_35efcdef6e9c8146.md) | Per-Mint Deduplication via Futures |
| `ADR-119` | [`ADR-156`](../../architecture/adrs/adr-156-blocktime-fallback-chain-with-slot-cache_7d05d544ae81f914.md) | BlockTime Fallback Chain with Slot Cache |
| `ADR-120` | [`ADR-157`](../../architecture/adrs/adr-157-kill-switch-via-observeonly-mode_4ce475ea8ba95d3f.md) | Kill Switch via Observe-Only Mode |
| `ADR-121` | [`ADR-158`](../../architecture/adrs/adr-158-prefer-helius-gettransactionsforaddress_3723df55692065ab.md) | Prefer Helius `getTransactionsForAddress` |
| `ADR-122` | [`ADR-159`](../../architecture/adrs/adr-159-circuit-breaker-for-tokenage-rpc_3536f247e62ab6d2.md) | Circuit Breaker for Token-Age RPC |
| `ADR-139` | [`ADR-160`](../../architecture/adrs/adr-160-reserve-based-pricing-for-price-per-token_aff3887e4d563b1b.md) | Reserve-Based Pricing for `price_per_token` |
