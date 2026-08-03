---
id: ade47e7977151283
kind: runbook
title: "Prod-Like Test DB Local Smoke Runbook"
alias: "pupil catalog oxygen until eye dose"
created: 2026-04-19
updated: 2026-08-03
doc_status: final
summary: "Historical operator procedure for three-venue certification against a prod-like test DB; private runners and database helpers are not distributed."
links:
  - rel: see_also
    path: <withheld-evidence>
    note: "Private venue-certification and pair-order rollout evidence"
anchors: []
tags:
  - runbook
  - smoke
  - certification
  - test-db
  - database
---

## 0. Overview

**Summary:**  
This runbook documents the historical operator loop for a reconciled
smoke-canary branch: prepare a prod-like test DB, run intentional three-venue
certification against operator-selected real WSOL/non-stable pools, inspect the
evidence packet, and reset the DB between live attempts.

> **Reference-release boundary:** the private certification runner and
> test-database administration helpers are not included. Commands below
> illustrate the historical procedure; they are not runnable from this
> distribution.

**Primary operator path:**  
`python <private-certification-runner> certify ...`

**Operational policy:**  
Production startup still owns objective runtime prerequisites. Venue certification belongs here, in canary/staging/predeploy, as an intentional rerunnable validation loop. Do not treat this runbook as a recurring production-startup checklist.

**Scope:**  
- Worktree: `<worktree-root>`
- Mainline source of truth: `<repo-root>`
- Local or prod-like smoke targets only
- PumpSwap, Raydium v4, and Raydium CPMM certification

**Non-goals:**  
- Recurring production-startup validation
- PumpSwap-only certification
- Reusing stale clean-room schema artifacts just because they made older smoke runs convenient

---

## 1. Pre-checks

- Activate the shared main-repo venv, not a worktree-local one:

```bash
cd <worktree-root>
source .venv/bin/activate
```

- Load the shared env if you are working from the dedicated canary worktree:

```bash
set -a
source .env
set +a
```

- Export the target prod-like test DB:

```bash
export TEST_DATABASE_URL="postgresql://<user>:<pass>@<host>:5432/helios_test_db"
```

- Live certification requires inherited wallet/provider env:
  - `TRADING_WALLET_PRIVATE_KEY`
  - `HELIUS_API_KEY` or the current direct-trading RPC/provider config

- Before a destructive reset or live run:
  - stop all local Helios writers pointed at the target DB
  - confirm the target is not production
  - confirm you are prepared for real BUY/SELL execution

Abort if any of these are true:
- `<private-test-db-setup>` or `<private-test-db-reset>` reports an unsafe target
- active sessions remain on the target DB and you did not intentionally leave them there
- you do not yet have one real WSOL/non-stable pool per venue
- the live wallet/provider env is missing

---

## 2. Baseline And Reset

The checked-in baseline artifacts in this branch now follow current mainline schema posture. The canary-only reset/admin layer still repairs live `open_positions.status` drift and schema-state edges so the prod-like loop stays usable between certification attempts.

Inspect the current target:

```bash
python <private-test-db-verifier> --db-url "$TEST_DATABASE_URL"
```

Apply the baseline to a fresh or empty target:

```bash
python <private-test-db-setup> \
  --db-url "$TEST_DATABASE_URL" \
  --apply
```

Reset an already-used prod-like target back to the deterministic baseline:

```bash
python <private-test-db-reset> \
  --db-url "$TEST_DATABASE_URL" \
  --apply \
  --confirm 'reset test_db'
```

Expected reset behavior:
- truncates only resettable public tables
- reapplies the seed bundle
- restores schema-state rows
- widens and repairs `open_positions.status` for current runtime values
- fails closed if active sessions or target-safety checks are not clean

Re-verify after setup or reset:

```bash
python <private-test-db-verifier> \
  --db-url "$TEST_DATABASE_URL" \
  --model-dir <private-runtime-model-dir>
```

---

## 3. Required Venue Inputs

Certification now requires one operator-selected real WSOL/non-stable pool for each venue:

- PumpSwap
- Raydium v4
- Raydium CPMM

Each selected pool must satisfy all of these:
- exactly one leg is WSOL
- the other leg is not a stable rail
- the pool is real and routable on current mainnet conditions

Record the chosen pools before you run the batch:

```bash
export CERT_OPERATOR="<operator-name>"
export CERT_PUMPSWAP_POOL="<pump-pool-address>"
export CERT_RAYDIUM_V4_POOL="<raydium-v4-pool-address>"
export CERT_RAYDIUM_CPMM_POOL="<raydium-cpmm-pool-address>"
```

---

## 4. Primary Certification Command

Run the full intentional batch:

```bash
python <private-certification-runner> \
  certify \
  --db-url "$TEST_DATABASE_URL" \
  --operator "$CERT_OPERATOR" \
  --pumpswap-pool-address "$CERT_PUMPSWAP_POOL" \
  --raydium-v4-pool-address "$CERT_RAYDIUM_V4_POOL" \
  --raydium-cpmm-pool-address "$CERT_RAYDIUM_CPMM_POOL" \
  --duration-seconds 180
```

What `certify` does:
- validates the target DB safety contract first
- bootstraps or repairs each selected pool against the current phase-0 pool-role contract
- runs mainline route proof for the selected venue on that same pool:
  - `WSOL -> token`
  - `token -> WSOL`
- runs one full-cycle live canary on that same pool
- aggregates a single JSON evidence packet with explicit per-venue certified or not-certified outcomes

What `certify` does not do:
- it does not reintroduce venue proof as a recurring production-startup gate
- it does not assume PumpSwap-only approved pools
- it does not silently pass a venue just because tx signatures exist

---

## 5. Evidence Expectations

The resulting JSON packet should include, per venue where persisted or available:

- venue, pool address, non-stable token mint, operator, capture timestamp
- bidirectional quote/build proof
- entry tx signature
- exit tx signature
- parsed or persisted trade evidence
- `executed_trades` accounting fields when present:
  - `input_mint`
  - `output_mint`
  - `qty_in`
  - `qty_out`
  - `price_usd`
  - `fx_rate`
  - `fx_estimated`
- `open_positions` settlement/status evidence when present
- an explicit `certified` or `not_certified` result with reasons

Treat a venue as not certified if:
- route proof failed
- the full-cycle run did not complete
- entry or exit tx evidence is missing
- persisted accounting or settlement evidence is missing, contradictory, or unbelievable

---

## 6. Legacy Single-Venue Modes

These remain available as debugging aids, not as the primary operator workflow:

- `data`
- `entry`
- `exit`
- `full-cycle`

They now require explicit `--pool-address`; there is no implicit PumpSwap default anymore.

Example debug run:

```bash
python <private-certification-runner> \
  full-cycle \
  --db-url "$TEST_DATABASE_URL" \
  --pool-address "$CERT_PUMPSWAP_POOL"
```

Use these only when you are isolating one venue/problem after the main batch or when you need a narrowly scoped rerun.

---

## 7. Cleanup

After any live attempt:

- inspect the JSON report path printed by the CLI
- if the run reported `reset_required`, do not trust the DB for another live attempt until you reset it
- if exit cleanup retained a durable override sidecar, inspect it before rerunning

Clean reset loop:

```bash
python <private-test-db-reset> \
  --db-url "$TEST_DATABASE_URL" \
  --apply \
  --confirm 'reset test_db'
python <private-test-db-verifier> --db-url "$TEST_DATABASE_URL"
```

---

## 8. Success Criteria

This branch is operationally ready for a refreshed certification run only when:

- the prod-like target can be set up, verified, reset, and re-verified cleanly
- `certify` accepts explicit PumpSwap, Raydium v4, and Raydium CPMM pools
- each venue can produce route proof plus full-cycle evidence on the same selected pool
- the output packet contains persisted accounting and settlement evidence, not just tx presence

If live execution is blocked, stop here and hand off the exact missing inputs:
- operator label
- target DB URL
- PumpSwap WSOL/non-stable pool
- Raydium v4 WSOL/non-stable pool
- Raydium CPMM WSOL/non-stable pool
- live wallet/provider env
