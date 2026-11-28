---
id: 1802fde080b07246
alias: blossom blood join accident already cart
kind: runbook
title: "Resolved Risk Mint Cutover"
created: 2026-04-21
updated: '2026-11-28'
doc_status: final
links:
  - rel: see_also
    id: 02251e0614fe4db7
    note: "Age-only enrichment and lifecycle exclusion knowledge base"
---

# Resolved risk mint cutover

This runbook verifies the resolved risky-token semantics on a production-like
database and describes a bounded repair. Use it to audit a production-like
target or to investigate drift after the rollout.

> **In this distribution:** the private verifier and its operational inputs are not included. This runbook records the historical procedure and makes no claim about the state of any production deployment; its commands cannot run from this checkout as written.

## Preconditions

- The target is an isolated production-like database.
- The required pool-role and snapshot-liquidity migrations have been applied
  and independently verified on that target.
- The required canonical hydration has completed on that target.
- `INACTIVE` remains terminal for this rollout.
- Do not combine this cutover with unrelated smoke-canary cleanup.

## Runtime flags

- `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true` is the intended default in code.
- `POOL_ROLE_DUAL_WRITE_ENABLED` and
  `SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT` are also on by default in
  current code.
- `TOKEN_AGE_USE_RESOLVED_RISK_MINT=false` is a bounded rollback or debug
  override, outside the intended mainline.

## Verify

A verification snapshot has three parts:

1. The narrow Phase 2 cutover report.
2. The current `potentially_established=true` set.
3. Any `INACTIVE` rows the report surfaces as review-only follow-up.

The private verifier writes the report. Illustrative command:

```bash
.venv/bin/python <private-cutover-verifier> \
  --output <private-cutover-report>
```

The verifier reads the target database from `TEST_DATABASE_URL` unless
`--db-url` is supplied. Its scope is intentionally narrow:

- reference pools, plus explicit `ORACLE_COMMITTEE_POOLS` address coverage;
- pools with open positions or live execution intents;
- pools still inside the lifecycle-derived operational window.

## Review the report

Check these sections of the JSON output:

| Section | Expected content |
| :-- | :-- |
| `phase0_drift_rows` | Must be empty before any apply run. |
| `reference_or_ambiguous_rows` | Expected for committee and reference scope. These rows are report-only; do not force them into tradable semantics. |
| `apply_candidates` | Bounded `potentially_established` repairs for `ACTIVE`, `EARLY_COOLDOWN` and `LATE_COOLDOWN` only. |
| `inactive_review_only` | An operator follow-up list only. This rollout reactivates nothing automatically. |

## Apply the repair (optional)

Run the limited apply only after the report is clean and reviewed:

```bash
.venv/bin/python <private-cutover-verifier> \
  --apply \
  --output <private-cutover-apply-report>
```

The apply:

- updates `potentially_established` only;
- applies only to `ACTIVE`, `EARLY_COOLDOWN` and `LATE_COOLDOWN`;
- refuses to run if it detects any Phase 0 pool-role drift in scope;
- never changes pool status;
- never reactivates `INACTIVE` rows.

## After the cutover

After an operator-controlled rollout and any bounded repair:

1. Keep `TOKEN_AGE_USE_RESOLVED_RISK_MINT=true`.
2. Restart the relevant runtime processes only if configuration or database
   state changed during the investigation.
3. Watch the discovery and lifecycle logs and the token-age metrics for the
   first cycle after any repair or restart.

Expected behavior:

- Age and lifecycle follow the resolved `main_token_mint`.
- Inverted WSOL/stable pools are no longer aged or demoted because the
  settlement mint landed on the parser's `base_mint`.
- Ambiguous and reference pools remain non-tradable for risky-token
  inference.

## Out of scope

- SOL FX-aware accounting operations. Phase 3 already implemented that
  runtime behavior.
- Direct SOL exit and WSOL route-matrix operations. Phase 4 already
  implemented those runtime and startup paths.
- Raw AMM price-semantic changes.
- A generic stale-row repair workflow.
- Generic `INACTIVE -> ACTIVE` runtime behavior.
