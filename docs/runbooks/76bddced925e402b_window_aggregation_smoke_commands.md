---
id: 76bddced925e402b
alias: "issue upon derive caution tomato better"
kind: runbook
title: "Window Aggregation Smoke – Quick Commands"
created: 2025-12-06
updated: '2026-11-28'
doc_status: final

links: []
anchors: []
---

# Window aggregation smoke commands

This historical procedure runs the window-level volume_usd smoke test. It
regenerates the offline swap economics and window spec, runs a bounded
backfill for the standard parity pools, and compares
`volume_windows_15s.volume_usd` against the offline spec for selected pools,
for example ALLO Meteora and Raydium V4 pools.

> **In this distribution:** the helper scripts, parity-pool inputs and fixtures, API captures and private database are not included. This runbook documents the historical operator method; its commands cannot run from a clean clone as written.

## Preconditions

All commands assume:

- CWD: `<repo-root>`.
- `.venv` exists and has all dependencies installed.
- `.env` provides `DATABASE_URL` and Helius configuration.

## Commands

Run the blocks in order. Step 1 is optional.

```bash
# 0) From repo root, activate .venv
cd <repo-root>
source .venv/bin/activate
```

```bash
# 1) (Optional) Regenerate swap economics + window spec

# 1.1 Swap economics for curated samples
PYTHONPATH=. python <private-swap-economics-inspector> \
  --samples-csv <private-validation-input> \
  --output-path <private-swap-economics-report>

# 1.2 Aggregate those swaps into 15s windows (offline spec)
PYTHONPATH=. python <private-window-aggregator> \
  --input-path <private-swap-economics-report> \
  --output-path <private-window-report>
```

```bash
# 2) Run backfill over parity pools with longer duration (e.g. 3h)
#    Populates swap_transactions + volume_windows_15s for pools in:
#    <private-parity-input>

BACKFILL_DURATION_MINUTES=180 PYTHONPATH=. \
<private-backfill-runner>
```

```bash
# 3) Compare a pool's windows in volume_windows_15s vs offline spec
#    Use an operator-selected public parity pool.

PYTHONPATH=. python <private-window-parity-checker> \
  --pools <public-parity-pool-address>
```

## Windows

A window is a 15-second bucket, wall-clock aligned and half-open:
`window_start ≤ t < window_start + 15s` in UTC, also written
`[start, start+15s)`. Example `window_start` values are `...:02:57:45Z`,
`...:09:01:30Z` and `...:09:02:15Z`.

## Manual validation

The operator validated a specific window this way:

1. **Pick a pool and a window (DB-backed only).** The pool must be in the
   operator's private parity set, so that backfill has written data. Confirm
   with `psql` that `volume_windows_15s` has a row for that
   `(pool_id, window_start)`.

2. **Collect swap signatures from Solscan.** For the chosen pool, collect
   **all swap signatures** whose swap time falls inside the window. Save them
   in the caller-supplied validation input, optionally with timestamps.

3. **Load the signatures into the offline spec.**
   - Append each signature to `<private-validation-input>` with:
     - `pool_address` = the selected pool id;
     - `dex_type` = `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora`
       or `pumpswap`, as appropriate;
     - `comment` = a short description (pool, window, "Solscan curated").
   - Run the inspector to decode each swap into JSON. It makes no database
     writes:

     ```bash
     PYTHONPATH=. python <private-swap-inspector> \
       --pool-id <POOL_ID> \
       --dex-type <DEX_TYPE> \
       --signature <SIGNATURE>
     ```

   - Regenerate the economics and window spec:

     ```bash
     PYTHONPATH=. python <private-swap-economics-inspector> \
       --samples-csv <private-validation-input> \
       --output-path <private-swap-economics-report>

     PYTHONPATH=. python <private-window-aggregator> \
       --input-path <private-swap-economics-report> \
       --output-path <private-window-report>
     ```

   - The aggregator output now contains a spec window with:
     - `pool_id = <POOL_ID>`
     - `window_start_utc = <chosen window>`
     - `swap_count` = the number of supplied Solscan swaps
     - `volume_usd_expected` = the sum of `volume_usd_expected` across those
       swaps

4. **Compare the spec with the database.**
   - Run the checker for that pool:

     ```bash
     PYTHONPATH=. python <private-window-parity-checker> \
       --pools <POOL_ID>
     ```

   - The checker looks up the spec window in `<private-window-report>`,
     queries `volume_windows_15s` for `(pool_id, window_start)`, and compares
     `swap_count_spec` with `db_swap_count` and `volume_usd_expected` with
     `db_volume_usd`, within tolerances.

## Checker results

| Result | Meaning |
| :-- | :-- |
| `[PASS]` | Parity within tolerances, for example on the ALLO Meteora windows. |
| `[FAIL]` | Either the spec is missing swaps or the aggregation has a real issue. |
| `[MISS]` | The spec has a window but the database has no row, or the reverse. This usually means the pool was not backfilled. |

If the checker reports `MISS` but `swap_transactions` has rows, treat it as a
pipeline gap. If both the database and the spec are empty, ignore that window.

## Rules

- Attempt parity checks only for pools in `<private-parity-input>`.
- Signatures are the primary input. OCR is needed only when RPC decode fails
  or when you want extra ground-truth evidence.
