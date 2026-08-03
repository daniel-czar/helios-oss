---
id: 1802fde080b07246
alias: blossom blood join accident already cart
kind: runbook
title: "Resolved Risk Mint Cutover"
created: 2026-04-21
updated: 2026-08-03
doc_status: final
links:
  - rel: see_also
    id: 02251e0614fe4db7
    note: "Age-only enrichment and lifecycle exclusion knowledge base"
---

# Runbook — Resolved Risk Mint Cutover

> **Reference-release boundary:** the private verifier and its operational
> inputs are not distributed. Commands below document the historical procedure;
> they are not a clean-clone runnable workflow and make no claim about a current
> production deployment.

## 0. Purpose

Describe the verification and bounded repair procedure for resolved risky-token
semantics, with no generic `INACTIVE -> ACTIVE` reactivation. This reference
does not assert the state of any production deployment.

## 1. Preconditions

- The target is an isolated production-like database.
- Required pool-role and snapshot-liquidity migrations have been applied and
  independently verified on that target.
- Required canonical hydration has completed on that target.
- `INACTIVE` remains terminal for this rollout.

## 2. Runtime Flags

- `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true` is now the intended default-on posture in code.
- `POOL_ROLE_DUAL_WRITE_ENABLED` and `SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT` are also default-on in current code.
- Setting `TOKEN_AGE_USE_RESOLVED_RISK_MINT=false` is now a bounded rollback/debug override, not the intended mainline story.
- Do not combine this cutover with unrelated smoke-canary cleanup.

## 3. Verification Snapshot

Use this when auditing a prod-like target or investigating drift after the rollout:

1. The narrow Phase 2 cutover report.
2. The current `potentially_established=true` set.
3. Any `INACTIVE` rows surfaced by the report as review-only follow-up.

Illustrative private verifier command:

```bash
.venv/bin/python <private-cutover-verifier> \
  --output <private-cutover-report>
```

Defaults:

- Target DB comes from `TEST_DATABASE_URL` unless `--db-url` is supplied.
- The scope is intentionally narrow:
  - reference pools plus explicit `ORACLE_COMMITTEE_POOLS` address coverage
  - pools with open positions or live execution intents
  - pools still inside the lifecycle-derived operational window

## 4. Report Review

Check these sections in the JSON output:

- `phase0_drift_rows`
  - Must be empty before any apply run.
- `reference_or_ambiguous_rows`
  - Expected for committee/reference scope; they are report-only and must not be forced into tradable semantics.
- `apply_candidates`
  - Bounded `potentially_established` repairs for `ACTIVE`, `EARLY_COOLDOWN`, and `LATE_COOLDOWN` only.
- `inactive_review_only`
  - Operator follow-up list only. No automatic reactivation happens in this rollout.

## 5. Optional Limited Apply

Use this only after the report is clean and reviewed:

```bash
.venv/bin/python <private-cutover-verifier> \
  --apply \
  --output <private-cutover-apply-report>
```

Apply behavior:

- Updates `potentially_established` only.
- Applies only to `ACTIVE`, `EARLY_COOLDOWN`, and `LATE_COOLDOWN`.
- Refuses to apply if any Phase 0 pool-role drift is detected in scope.
- Never changes pool status.
- Never reactivates `INACTIVE` rows.

## 6. Current Runtime Posture

After an operator-controlled rollout and any bounded repair:

1. Keep `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true`.
2. Restart the relevant runtime processes only if configuration or DB state changed during investigation.
3. Watch discovery/lifecycle logs and token-age metrics for the first cycle after any repair or restart.

## 7. Expected Post-Cutover Behavior

- Age and lifecycle now follow resolved `main_token_mint`.
- Inverted WSOL/stable pools no longer get aged or demoted because the settlement mint landed on parser `base_mint`.
- Ambiguous/reference pools remain non-tradable for risky-token inference.

## 8. Non-Goals

- No SOL FX-aware accounting operations in this runbook. Phase 3 already implemented that runtime behavior.
- No direct SOL exit or WSOL route-matrix operation in this runbook. Phase 4 already implemented those runtime/startup paths.
- No raw AMM price-semantic changes.
- No generic stale-row repair workflow.
- No generic `INACTIVE -> ACTIVE` runtime behavior.
