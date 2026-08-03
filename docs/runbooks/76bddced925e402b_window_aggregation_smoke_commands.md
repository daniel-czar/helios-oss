---
id: 76bddced925e402b
alias: "issue upon derive caution tomato better"
kind: runbook
title: "Window Aggregation Smoke – Quick Commands"
created: 2025-12-06
updated: 2026-08-03
doc_status: final

links: []
anchors: []
---

> **Reference-release boundary:** this is a historical operator procedure. Its
> helper scripts, parity-pool inputs, API captures, and private database are not
> distributed. Commands below document the method; they are not a clean-clone
> runnable workflow.

## Context & Why

Historical procedure for the **window-level volume_usd smoke test**:

- Regenerate the offline economics + window specs.
- Run a bounded backfill for the standard parity pools.
- Compare `volume_windows_15s.volume_usd` against the offline spec for selected pools (e.g., ALLO Meteora, Raydium V4 pools).

The private parity-pool fixtures used by this procedure are not distributed.

All commands assume:

- CWD: `<repo-root>`
- `.venv` exists and has all dependencies installed.
- `.env` provides `DATABASE_URL` and Helius configuration.

## Commands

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

## Manual Validation Workflow

This was the operator pattern for validating a specific window.

1. **Pick a pool and window (DB-backed only)**
   - Pool must be present in the operator's private parity set so backfill has
     written data.
   - Window is a 15s bucket: `window_start ≤ t < window_start + 15s`, where `window_start` is one of:
     - `...:02:57:45Z`, `...:09:01:30Z`, `...:09:02:15Z`, etc.
   - You confirm there is a `volume_windows_15s` row for that `(pool_id, window_start)` via `psql`.

2. **Collect swap signatures from Solscan**
   - For the chosen pool and window:
     - Collect **all swap signatures** where the swap time satisfies  
       `window_start ≤ t < window_start + 15s` (UTC).
   - Save the signatures in the caller-supplied validation input, optionally
     with timestamps.

3. **Load signatures into the offline spec**
   - Append each signature to `<private-validation-input>` with:
     - `pool_address` = selected pool id.
     - `dex_type` = `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora`, or `pumpswap` as appropriate.
     - `comment` = short description (pool, window, "Solscan curated").
   - Run the inspector to decode each swap into JSON (no DB writes):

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

   - The aggregator now contains a spec window with:
     - `pool_id = <POOL_ID>`
     - `window_start_utc = <chosen window>`
     - `swap_count` = number of supplied Solscan swaps.
     - `volume_usd_expected` = sum of `volume_usd_expected` across those swaps.

4. **Compare the spec with the database**
   - Run the checker for that pool:

     ```bash
     PYTHONPATH=. python <private-window-parity-checker> \
       --pools <POOL_ID>
     ```

   - The script:
     - Looks up the spec window in `<private-window-report>`.
     - Queries `volume_windows_15s` for `(pool_id, window_start)`.
     - Compares:
       - `swap_count_spec` vs `db_swap_count`.
       - `volume_usd_expected` vs `db_volume_usd` (with tolerances).
   - Interpret the output:
     - `[PASS]` → parity within tolerances (e.g., ALLO Meteora windows).
     - `[FAIL]` → either missing swap(s) in spec or a real aggregation issue.
     - `[MISS]` → spec has a window but DB has no row (or vice versa); usually means the pool was not backfilled.

5. **Rules of engagement**
   - We only attempt parity checks for pools in `<private-parity-input>`.
   - Windows are always 15s, wall-clock aligned and half-open (`[start, start+15s)`).
   - Signatures are the primary input; OCR is only needed when RPC decode fails or we want extra ground-truth evidence.
   - If the checker reports `MISS` but `swap_transactions` has rows, we treat that as a pipeline gap; if both DB and spec are empty, we ignore that window.
