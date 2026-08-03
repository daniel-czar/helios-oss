---
id: 02251e0614fe4db7
kind: kb
title: "Age-Only Enrichment & Lifecycle Exclusion (RPC)"
created: 2025-11-20
updated: 2026-05-04
domain: technical
subsystem: prediction_and_models
doc_role: concept
canon_status: current
summary: "Age-only enrichment classifies token age (FRESH/OLD/FRESH_UNVERIFIED/SUSPICIOUS) and excludes established pools from ACTIVE monitoring. Eliminates holder-fetch complexity."
tags: [age, enrichment, lifecycle, exclusion, established, freshness]
projects: [project_helios]
code_paths:
  - helios/lifecycle_module.py
  - helios/orchestrator/pipeline/stages/
anchors:
  - id: 02251e0614fe4db7-CO
    key: concepts
    heading: "3. Core Concepts & Model"
  - id: 02251e0614fe4db7-ME
    key: mechanics
    heading: "4. How It Works"
  - id: 02251e0614fe4db7-OP
    key: operations
    heading: "6. Operations"
---

# Knowledge Base — Age-Only Enrichment & Lifecycle Exclusion (RPC)

## 0. Overview

**Summary:**  
The RPC pipeline classifies token age (FRESH, OLD, FRESH_UNVERIFIED, SUSPICIOUS) and uses an age‑only enrichment model: when the governing risky-token mint is classified OLD, we set `pools.potentially_established=true`. In the current pair-order rollout posture, `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true` is the intended default, so runtime/business readers use resolved `main_token_mint` semantics. Setting the flag to `false` reverts to legacy parser `base_mint` behavior for bounded rollback/debug use only. The Lifecycle Processor remains the single authority for status transitions and demotes ACTIVE + established pools to INACTIVE when `EXCLUDE_ESTABLISHED_POOLS=true`. New pools insert as ACTIVE, preserving a monotone lifecycle.

**Why:**  
Age‑only enrichment eliminates holder‑fetch complexity and cost, aligns with available RPC data, and matches the legacy intent (exclude mature tokens from ACTIVE monitoring) while maintaining a clean separation of concerns: TokenAgeVerifier analyzes; Lifecycle acts.

---

## 1. Decisions

- Established = age‑only (OLD classification) — no token holders, no unique trader signals used.
- TokenAgeVerifier sets `potentially_established=true` for OLD; does not change status.
- `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true` is the intended mainline default and makes validation, discovery enrichment, labeller tradable-token lookups, and lifecycle established exclusion use resolved `main_token_mint` semantics.
- `TOKEN_AGE_USE_RESOLVED_RISK_MINT=false` preserves legacy parser-base behavior, but now serves only as a bounded rollback/debug override.
- In resolved mode, ambiguous/reference pools fail closed for tradable risky-token inference; they are not silently reinterpreted as normal tradable rows.
- Lifecycle Processor is the single authority for status transitions; performs established exclusion.
- New pools insert as `status=ACTIVE`; lifecycle later demotes.
- SUSPICIOUS is label‑only (for now); no status action until bonding‑curve (pump.fun) behavior is validated.

---

## 2. Rationale

- Reliable inputs: We already compute first‑mint time via Helius; holders are not ingested in RPC.
- Cost control: Avoids adding a holders pipeline; reuses age classification we already run for gating.
- Invariant safety: Avoids INACTIVE→ACTIVE flips by centralizing status changes in lifecycle.
- Ops clarity: Exclusion behavior is obvious and audited via DB and lifecycle logs.

---

## 3. Core Concepts & Model

- TokenAgeVerifier (analysis): classifies the governing risky-token mint; persists first mint time; exposes metrics.
- Enrichment flag: `pools.potentially_established=true` when OLD; used as a lifecycle predicate.
- Lifecycle transitions: time‑based ACTIVE→EARLY→LATE→INACTIVE, plus established exclusion (ACTIVE→INACTIVE if `potentially_established=true` and `EXCLUDE_ESTABLISHED_POOLS=true`).
- Resolved risky-token mode: `main_token_mint` is the governing mint for tradable-token business logic; WSOL/USDC/USD1 on the settlement side must not be aged or demoted just because parser order placed them on `base_mint`.
- Split responsibilities: Verifier sets a flag; Lifecycle updates status.

---

## 4. How It Works

1. Enhanced discovery auto‑inserts validated pools as `status=ACTIVE` with `potentially_established=false`.
2. Background age verification runs for each inserted pool:
   - If classification is OLD, set `potentially_established=true` (no status change).
   - If SUSPICIOUS, label only (no status change now).
3. Lifecycle Processor runs periodically (e.g., 60s):
   - Demotes any ACTIVE pool with `potentially_established=true` to INACTIVE via a conditional update.
4. Per‑status sampling continues to operate independently for HTTP RPC cost reduction.

### Flagged Governing-Mint Semantics

- Flag off:
  - Validation freeze checks use parser `base_mint`.
  - Token age classification uses parser `base_mint`.
  - Labeller tradable-token lookups keep using parser-base assumptions.
  - Lifecycle exclusion trusts the existing `potentially_established` flag as before.
- Flag on:
  - Validation freeze checks use resolved `main_token_mint`.
  - Token age classification uses resolved `main_token_mint`.
  - Discovery age enrichment and lifecycle exclusion align to resolved risky-token semantics.
  - Labeller tradable-token heuristics use resolved token and settlement sides, not raw parser order.
  - Ambiguous/reference pools fail closed instead of being guessed into tradable semantics.

**Code anchors:**
- Insert ACTIVE: `helios/collectors/pool_discovery_enhanced.py:_auto_insert_pools`
- Age enrichment: `helios/collectors/pool_discovery_enhanced.py:_verify_age_background`
- Lifecycle exclusion: `helios/lifecycle_module.py` (established exclusion block)
- Config: `helios/config.py` (ENABLE_LIFECYCLE_PROCESSOR, EXCLUDE_ESTABLISHED_POOLS, token‑age keys)

---

## 5. Examples

- New pool, young token → ACTIVE remains; `potentially_established=false`.
- Legacy mode: new pool, parser `base_mint` OLD → `potentially_established=true` set; lifecycle demotes to INACTIVE next run.
- Resolved mode: inverted WSOL/token pool with fresh memecoin `main_token_mint` → WSOL is not treated as the risky token; `potentially_established` remains false.
- Resolved mode: inverted WSOL/token pool with old memecoin `main_token_mint` → `potentially_established=true` set; lifecycle can demote the pool next run.
- SUSPICIOUS (late MintTo or no MintTo) → labeled; lifecycle unchanged (future optional handling).

---

## 6. Operations

### Configuration
- `ENABLE_LIFECYCLE_PROCESSOR=true` — runs lifecycle/exclusions.
- `EXCLUDE_ESTABLISHED_POOLS=true` — demotes ACTIVE + established.
- Age classifier controls: `TOKEN_AGE_THRESHOLD_DAYS`, `MAX_TOKEN_AGE_FETCH_PAGES`, `TOKEN_AGE_*_MINT_POSITION`, `TOKEN_AGE_GATING_ENABLED`.
- Phase 2 cutover flag: `TOKEN_AGE_USE_RESOLVED_RISK_MINT` (current intended default: `true`).

### Monitoring
- Metrics: `helios_token_age_classification_total{classification}`, lifecycle logs for exclusions.
- Suggested (optional): `helios_token_age_enrichment_total{action="flag_set"}`.

### Validation SQL
```sql
-- Verify new pools start ACTIVE
SELECT pool_address, status, potentially_established, created_time
FROM pools
WHERE created_time > NOW() - INTERVAL '5 minutes';

-- Verify that OLD pools get flagged and lifecycle demotes them
SELECT pool_address, status, potentially_established
FROM pools
WHERE potentially_established = true;
```

### Troubleshooting
- Flag set but no demotion: ensure lifecycle is enabled and exclusion flag is true.
- Over‑exclusion: tune `TOKEN_AGE_THRESHOLD_DAYS` upward; review logs.
- Inverted WSOL/stable pool was excluded unexpectedly while running with `TOKEN_AGE_USE_RESOLVED_RISK_MINT=false`: that is the legacy parser-base behavior. Return to the default resolved-mint posture after the bounded investigation is complete.
- SUSPICIOUS false positives: expected label‑only; no status action by design.

---

## 7. FAQ

- Why insert ACTIVE? It matches legacy stance and avoids INACTIVE→ACTIVE transitions later.
- Why not use holders? RPC path doesn’t ingest holder counts; age is reliable and sufficient for exclusion.
- What about bonding‑curve tokens (pump.fun)? We label SUSPICIOUS, but take no action until we understand their patterns.
- What changed in Phase 2? Runtime and business readers moved onto resolved
  `main_token_mint` semantics, and current code now defaults
  `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true`. The report/apply helper remains
  available for bounded audits or repairs on still-live rows; `INACTIVE`
  reactivation remains out of scope.

---

## 8. References
- Proto: not distributed
- Implementation: not distributed
- Discovery: `helios/collectors/pool_discovery_enhanced.py`
- Lifecycle: `helios/lifecycle_module.py`
- Config: `helios/config.py`
- Phase 2 runbook: `docs/runbooks/1802fde080b07246_phase2_resolved_risk_mint_cutover_runbook.md`
