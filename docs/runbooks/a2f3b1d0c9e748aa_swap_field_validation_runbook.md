---
id: a2f3b1d0c9e748aa
alias: "pepper outside injury need innocent fence"
kind: runbook
title: "Runbook – Swap Field Validation & Window Aggregation"
created: 2025-12-05
updated: 2026-08-03
doc_status: final

links:
  - rel: see_also
    id: 831c3c440ae84aa6
    note: "KB – Raydium V4 Reserve Semantics"

anchors:
  - id: 3a4f7e6a2e0a4c3a
    key: procedure
    heading: "3. Procedure"
  - id: f91a0d8a2eae4f3c
    key: verification
    heading: "4. Verification"
---

# Runbook – Swap Field Validation & Window Aggregation

> **Reference-release boundary:** this is a historical operator procedure. Its
> curated CSVs, API captures, comparison files, and helper scripts are not
> distributed. Commands below illustrate the validation method; they are not a
> clean-clone runnable workflow.

## 0. Overview

**Summary:**  
Historical method for using a **swap inspector** and **window aggregation
helper** to validate swap fields against a public explorer and aggregate them
into 15-second windows.

**Currency note:** The procedure is venue-agnostic and predates the ADR-163 direct-swap canonicalization, but the field-level validation contract (direction, amounts, reserves vs Solscan) is unchanged. Use this runbook to validate any AMM venue currently routed through `helios/trading/direct_swap/builders/` or via Jupiter fallback.

**Scope:**  
- Local development only (no DB writes).  
- Applies to curated validation samples defined under `<private-capture-output>/`.

**Prerequisites:**  
- Python 3.11 virtualenv set up in the repo root and activated:

  ```bash
  python -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt -r requirements-dev.txt
  ```

- Environment:
  - `HELIUS_API_KEY` / `HELIUS_RPC_URL` configured (inspector talks to Helius).
  - No special feature flags.

**Non-goals:**  
- This runbook does **not** cover running the full backfill orchestrator or writing any data to Postgres. It is read-only, RPC-only tooling for validation.

---

## 1. Safety & Pre-checks

- This workflow is read-only (RPC only); no DB or on-chain writes.
- Confirm `.venv` is active:

  ```bash
  which python
  # should point inside .venv
  ```

- Confirm Helius configuration (if missing, inspector will fail with RPC errors):

  ```bash
  test -n "${HELIUS_RPC_URL:-}" && echo "HELIUS_RPC_URL is configured"
  test -n "${HELIUS_API_KEY:-}" && echo "HELIUS_API_KEY is configured"
  ```

---

## 2. Preparation

### 2.1 Curated sample list

- The private procedure used two CSVs under an operator capture directory:
  - `<private-validation-input>` – original, broader sample set.
  - `<private-validation-input>` – **dedicated set** used for field-level validation and this runbook.
- Each row in `<private-validation-input>` has:
  - `signature` – transaction signature (Solscan, RPC, etc.).
  - `pool_address` – AMM pool state account.
  - `dex_type` – one of `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora`, `pumpswap`.
  - `comment` – human description (BUY/SELL, route, amounts).

If you add new validation swaps:
- Append rows to `<private-validation-input>`.
- Ensure you also create matching Solscan OCR files under `<private-explorer-comparison-inputs>` if you want explorer comparisons.

### 2.2 Inspector scripts

Two private helper scripts implemented the procedure:

- `<private-swap-inspector>` – fetch + decode a single swap (no DB writes).
- `<private-window-aggregator>` – aggregate decoded swaps into 15s windows (offline, no RPC).

---

## 3. Procedure

### 3.1 Run inspector over all field-validation samples

Illustrative private procedure from the repo root with `.venv` activated:

```bash
CSV="<private-validation-input>"

while IFS=, read -r signature pool_address dex_type comment; do
  # skip header
  if [ "$signature" = "signature" ]; then
    continue
  fi

  PYTHONPATH=. python <private-swap-inspector> \
    --pool-id "$pool_address" \
    --dex-type "$dex_type" \
    --signature "$signature"
done < "$CSV"
```

**Expected:**
- For each row in the CSV, you see:

  ```text
  Wrote decoded swap to <private-capture-output>/<pool>_<sigprefix>_<timestamp>.json
  ```

- The directory `<private-capture-output>/` now contains one or more JSON files per sample (latest file per signature is the one to use).

**Notes:**
- The inspector makes **RPC calls** to Helius (`getAccountInfo`, `getTransaction`).
- It never touches the database; all outputs are JSON files.

### 3.2 Inspect a single swap (ad hoc)

To re-run or inspect a single transaction:

```bash
PYTHONPATH=. python <private-swap-inspector> \
  --pool-id <public-pool-address> \
  --dex-type raydium_v4 \
  --signature <public-transaction-signature>
```

**Expected:**
- A JSON file like:

  ```text
  <private-capture-output>/<pool>_<sigprefix>_YYYYMMDDTHHMMSSZ.json
  ```

### 3.3 Optional: aggregate swaps into 15s windows

This step is **optional** and only needed if you want to check window-level volume behavior; it does not affect swap-level validation.

Run:

```bash
PYTHONPATH=. python <private-window-aggregator> \
  --samples-csv <private-validation-input> \
  --input-dir <private-capture-output> \
  --output-path <private-capture-output>/<private-window-report>
```

**Expected:**
- Output file:

  ```text
  <private-capture-output>/<private-window-report>
  ```

- Structure:
  - `meta` – generated_at_utc, window size, sample counts.
  - `windows[]` – per (pool_id, window_start) 15s bucket:
    - `pool_id`, `dex_type`, `window_start`, `window_end`, `swap_count`, `total_volume_usd`, `swaps[]`.
  - `missing_samples[]` – rows from the CSV that had no matching JSON.

**Notes:**
- The aggregator does **not** talk to RPC or DB; it only reads inspector JSONs.
- It uses the same 15s alignment logic as `VolumeCalculator._align_to_15s`:
  - Floor timestamps to the nearest 15-second boundary.

---

## 4. Verification

### 4.1 Swap-level JSON vs Solscan (direction, amounts, reserves)

For a given sample:

1) Locate the JSON:

```bash
ls <private-capture-output> | grep <sigprefix>
```

2) Extract key fields with `jq`:

```bash
jq '{
  signature: .meta.signature,
  pool_id: .meta.pool_id,
  dex_type: .meta.dex_type,
  base_mint: .pool_context.base_mint,
  quote_mint: .pool_context.quote_mint,
  base_decimals: .pool_context.base_decimals,
  quote_decimals: .pool_context.quote_decimals,
  direction: .swap.direction,
  input_token: .swap.input_token,
  output_token: .swap.output_token,
  input_amount_ui: .swap.input_amount_ui,
  output_amount_ui: .swap.output_amount_ui,
  pool_coin_after: .swap.pool_coin_after,
  pool_pc_after: .swap.pool_pc_after
}' <private-capture-output>/<file>.json
```

3) Compare against the corresponding Solscan capture:
- Open the matching `*_swap_summary_and_balances.txt` in `<private-explorer-comparison-inputs>`.
- Ensure:
  - Direction and `input_token` / `output_token` match the BUY/SELL story.
  - `input_amount_ui` / `output_amount_ui` match the “Swap … for …” line.
  - `pool_coin_after` / `pool_pc_after`, once converted to UI using decimals, match the pool vault `Balance After` values in the Token Balance Change section.

### 4.2 Window aggregates (optional)

- Inspect `<private-capture-output>/<private-window-report>`:
  - Confirm `meta.samples_with_json` equals the number of samples you care about.
  - For any window of interest, check that `swap_count` and the list of `swaps[]` match your expectations (e.g., 1 swap for a single-sample window).
  - If `volume_usd` has been populated at the swap level, `total_volume_usd` should be the sum across `swaps[].volume_usd`.

---

## 5. Rollback

No rollback is necessary; all steps are read-only and generate files under the
operator's private capture output.
To clean up artifacts, you can remove the generated JSONs:

```bash
rm <private-capture-output>/*.json
rm <private-capture-output>/<private-window-report>
```

---

## 6. Troubleshooting

- **Symptom:** `getTransaction returned no data for signature ...`  
  **Cause:** Signature typo or tx not yet available on the configured RPC endpoint.  
  **Remedy:**  
  - Re-copy the signature from Solscan (use the copy button).
  - Update the `signature` in both:
    - `<private-validation-input>`.
    - The corresponding `*_swap_summary_and_balances.txt` header line if needed.

- **Symptom:** Inspector JSON written, but reserves do not match Solscan for V4.  
  **Cause:** Using older code without the `postTokenBalances` V4 reserves fix.  
  **Remedy:**  
  - Ensure you are on a commit that includes `fix: correct raydium v4 post-swap reserves`.  
  - Re-run the inspector for the affected signatures.

- **Symptom:** Aggregator reports `samples_missing_json > 0`.  
  **Cause:** JSON for some signatures has not been generated (inspector not run or failed).  
  **Remedy:**  
  - Re-run the inspector loop.
  - Confirm each failing signature decodes without RPC errors.

---

## 7. References

- Coverage and validation evidence: private artifacts withheld
- [KB – V4 reserves](../knowledge/pricing_and_liquidity/raydium_v4_reserve_semantics_831c3c440ae84aa6.md)
- Swap inspector script: `<private-swap-inspector>`
- Window aggregator script: `<private-window-aggregator>`
