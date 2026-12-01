---
id: 02251e0614fe4db7
kind: kb
title: "Age-Only Enrichment & Lifecycle Exclusion (RPC)"
created: 2025-11-20
updated: 2026-12-01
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
    heading: "Model"
  - id: 02251e0614fe4db7-ME
    key: mechanics
    heading: "How it works"
  - id: 02251e0614fe4db7-OP
    key: operations
    heading: "Operations"
---

# Age-only enrichment and lifecycle exclusion

The RPC pipeline classifies token age as FRESH, OLD, FRESH_UNVERIFIED or
SUSPICIOUS. When the governing risky-token mint is OLD, the pool is marked
`pools.potentially_established=true`. The Lifecycle Processor then demotes
ACTIVE + established pools to INACTIVE when `EXCLUDE_ESTABLISHED_POOLS=true`.
New pools insert as ACTIVE, which keeps the lifecycle monotone.

## Model

- **Established means age only.** A pool is established when its governing
  mint is classified OLD. Token holders and unique-trader signals are not
  used.
- **TokenAgeVerifier analyses; Lifecycle acts.** `TokenAgeVerifier`
  classifies the governing risky-token mint, persists the first mint time,
  exposes metrics and sets `pools.potentially_established=true` for OLD. It
  does not change status.
- **Lifecycle is the single authority for status transitions.** It runs the
  time-based ACTIVE→EARLY→LATE→INACTIVE transitions and the established
  exclusion (ACTIVE→INACTIVE when `potentially_established=true` and
  `EXCLUDE_ESTABLISHED_POOLS=true`).
- **New pools insert as `status=ACTIVE`;** lifecycle demotes them later.
- **SUSPICIOUS (late MintTo or no MintTo) is label-only for now.** No status
  action follows until bonding-curve (pump.fun) behavior is validated.
- **Resolved risky-token mode.** `main_token_mint` is the governing mint for
  tradable-token business logic. WSOL/USDC/USD1 on the settlement side must
  not be aged or demoted just because parser order placed them on
  `base_mint`. Ambiguous/reference pools fail closed for tradable risky-token
  inference; they are not silently reinterpreted as normal tradable rows.

## Why age only

- **Reliable inputs.** First-mint time already comes from Helius; the RPC
  path does not ingest holder counts. Age is reliable and sufficient for
  exclusion.
- **Cost control.** Age-only enrichment removes holder-fetch complexity and
  cost: it reuses the age classification already run for gating instead of
  adding a holders pipeline.
- **Legacy intent.** It keeps the legacy goal of excluding mature tokens from
  ACTIVE monitoring.
- **Invariant safety.** Centralising status changes in lifecycle avoids
  INACTIVE→ACTIVE flips. Inserting new pools as ACTIVE matches the legacy
  stance and avoids those transitions later.
- **Ops clarity.** Exclusion behavior is obvious and audited through the
  database and lifecycle logs.

## How it works

1. Enhanced discovery auto-inserts validated pools as `status=ACTIVE` with
   `potentially_established=false`.
2. Background age verification runs for each inserted pool:
   - OLD: set `potentially_established=true` (no status change);
   - SUSPICIOUS: label only (no status change).
3. The Lifecycle Processor runs periodically (e.g., 60s) and demotes any
   ACTIVE pool with `potentially_established=true` to INACTIVE through a
   conditional update.
4. Per-status sampling runs independently, for HTTP RPC cost reduction.

### Governing mint: `TOKEN_AGE_USE_RESOLVED_RISK_MINT`

`TOKEN_AGE_USE_RESOLVED_RISK_MINT=true` is the default, so runtime and
business readers use resolved `main_token_mint` semantics. Setting it to
`false` restores legacy parser `base_mint` behavior, for bounded rollback or
debugging only.

| Reader | Flag off (legacy) | Flag on (default) |
| :-- | :-- | :-- |
| Validation freeze checks | parser `base_mint` | resolved `main_token_mint` |
| Token age classification | parser `base_mint` | resolved `main_token_mint` |
| Discovery age enrichment and lifecycle exclusion | lifecycle trusts the existing `potentially_established` flag as before | aligned to resolved risky-token semantics |
| Labeller tradable-token lookups | parser-base assumptions | resolved token and settlement sides, not raw parser order |
| Ambiguous/reference pools | (not specified) | fail closed instead of being guessed into tradable semantics |

Phase 2 moved runtime and business readers onto resolved `main_token_mint`
semantics. The report/apply helper remains available for bounded audits or
repairs on still-live rows; `INACTIVE` reactivation is out of scope.

Code anchors:

- Insert ACTIVE: `helios/collectors/pool_discovery_enhanced.py:_auto_insert_pools`
- Age enrichment: `helios/collectors/pool_discovery_enhanced.py:_verify_age_background`
- Lifecycle exclusion: `helios/lifecycle_module.py` (established exclusion block)
- Config: `helios/config.py` (ENABLE_LIFECYCLE_PROCESSOR, EXCLUDE_ESTABLISHED_POOLS, token‑age keys)

## Examples

| Case | Result |
| :-- | :-- |
| Legacy mode: new pool, parser `base_mint` OLD | `potentially_established=true` set; lifecycle demotes to INACTIVE next run |
| Resolved mode: inverted WSOL/token pool, fresh memecoin `main_token_mint` | WSOL is not treated as the risky token; `potentially_established` remains false |
| Resolved mode: inverted WSOL/token pool, old memecoin `main_token_mint` | `potentially_established=true` set; lifecycle can demote the pool next run |

## Operations

### Configuration

- `ENABLE_LIFECYCLE_PROCESSOR=true` runs lifecycle and exclusions.
- `EXCLUDE_ESTABLISHED_POOLS=true` demotes ACTIVE + established pools.
- Age classifier controls: `TOKEN_AGE_THRESHOLD_DAYS` (7),
  `MAX_TOKEN_AGE_FETCH_PAGES` (2) and `TOKEN_AGE_*_MINT_POSITION` are
  constants hard-coded in `AppConfig`; `TOKEN_AGE_GATING_ENABLED` is read
  from the environment (default `true`). With it `false`, discovery does not
  set `potentially_established` and makes no status change; it only records
  the `would_*` decision metric. Pools keep the `ACTIVE` status they were
  inserted with until lifecycle or another component demotes them.
- Phase 2 cutover flag: `TOKEN_AGE_USE_RESOLVED_RISK_MINT` (default `true`).

### Monitoring

- Metrics: `helios_token_age_classification_total{classification}`, plus
  lifecycle logs for exclusions.
- No metric counts the flag being set; each one logs
  `Age-only enrichment: set potentially_established=true (OLD)`.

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

| Symptom | Action |
| :-- | :-- |
| Flag set but no demotion | Check that lifecycle is enabled and the exclusion flag is true. |
| Over-exclusion | Raise `TOKEN_AGE_THRESHOLD_DAYS` in `AppConfig`; review the logs. |
| An inverted WSOL/stable pool was excluded while running with `TOKEN_AGE_USE_RESOLVED_RISK_MINT=false` | That is the legacy parser-base behavior. Return to the default resolved-mint posture once the bounded investigation is complete. |
| SUSPICIOUS false positives | Expected: label-only, no status action by design. |

## References

- Proto: not distributed
- Implementation: not distributed
- Discovery: `helios/collectors/pool_discovery_enhanced.py`
- Lifecycle: `helios/lifecycle_module.py`
- Config: `helios/config.py`
- Phase 2 runbook: `docs/runbooks/1802fde080b07246_phase2_resolved_risk_mint_cutover_runbook.md`
