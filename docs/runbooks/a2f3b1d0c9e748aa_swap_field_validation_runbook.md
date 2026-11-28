---
id: a2f3b1d0c9e748aa
alias: "pepper outside injury need innocent fence"
kind: runbook
title: "Runbook – Swap Field Validation & Window Aggregation"
created: 2025-12-05
updated: '2026-11-28'
doc_status: final

links:
  - rel: see_also
    id: 831c3c440ae84aa6
    note: "KB – Raydium V4 Reserve Semantics"

anchors:
  - id: 3a4f7e6a2e0a4c3a
    key: procedure
    heading: "Procedure"
  - id: f91a0d8a2eae4f3c
    key: verification
    heading: "Verification"
---

# Swap field validation and window aggregation

This historical operator procedure uses a swap inspector to check decoded
swap fields (direction, amounts, reserves) against a public explorer, and a
window aggregation helper to group the swaps into 15-second windows. It is
read-only, RPC-only tooling for local development: no database or on-chain
writes.

> **In this distribution:** the curated CSVs, API captures, comparison files and helper scripts are not included. The commands illustrate the validation method; they cannot run from a clean clone as written.

The procedure is venue-agnostic. It predates the ADR-163 direct-swap
canonicalization, but the field-level validation contract (direction,
amounts, reserves vs Solscan) is unchanged. It applies to any AMM venue
currently routed through `helios/trading/direct_swap/builders/` or via the
Jupiter fallback.

It covers the curated validation samples defined under
`<private-capture-output>/`. Running the full backfill orchestrator and
writing data to Postgres are out of scope.

## Preconditions

- A Python 3.11 virtualenv in the repository root, activated:

  ```bash
  python -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt -r requirements-dev.txt
  ```

- Confirm that `.venv` is active:

  ```bash
  which python
  # should point inside .venv
  ```

- `HELIUS_API_KEY` / `HELIUS_RPC_URL` configured. The inspector talks to
  Helius and fails with RPC errors without them:

  ```bash
  test -n "${HELIUS_RPC_URL:-}" && echo "HELIUS_RPC_URL is configured"
  test -n "${HELIUS_API_KEY:-}" && echo "HELIUS_API_KEY is configured"
  ```

- No special feature flags.

## Inputs

### Sample list

The private procedure used two CSVs in an operator capture directory:

- `<private-validation-input>`: the original, broader sample set.
- `<private-validation-input>`: the dedicated set for field-level
  validation, used by this runbook.

Each row in `<private-validation-input>` has these columns:

| Column | Contents |
| :-- | :-- |
| `signature` | transaction signature (Solscan, RPC, etc.) |
| `pool_address` | AMM pool state account |
| `dex_type` | one of `raydium_v4`, `raydium_cpmm`, `raydium_clmm`, `meteora`, `pumpswap` |
| `comment` | human description (BUY/SELL, route, amounts) |

To add a validation swap, append a row to `<private-validation-input>`. For
an explorer comparison, also create the matching Solscan OCR file under
`<private-explorer-comparison-inputs>`.

### Helper scripts

Two private helper scripts implemented the procedure:

| Script | Does | Reads and writes |
| :-- | :-- | :-- |
| `<private-swap-inspector>` | fetches and decodes a single swap | RPC calls to Helius (`getAccountInfo`, `getTransaction`); writes JSON files, never the database |
| `<private-window-aggregator>` | aggregates decoded swaps into 15-second windows | reads inspector JSONs only; no RPC or database |

## Procedure

### Run the inspector over all samples

From the repository root, with `.venv` active (illustrative private
procedure):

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

Expected output:

- One line per CSV row:

  ```text
  Wrote decoded swap to <private-capture-output>/<pool>_<sigprefix>_<timestamp>.json
  ```

- `<private-capture-output>/` then holds one or more JSON files per sample.
  Use the latest file for each signature.

### Inspect a single swap

To re-run or inspect one transaction:

```bash
PYTHONPATH=. python <private-swap-inspector> \
  --pool-id <public-pool-address> \
  --dex-type raydium_v4 \
  --signature <public-transaction-signature>
```

Expected output:

- A JSON file like:

  ```text
  <private-capture-output>/<pool>_<sigprefix>_YYYYMMDDTHHMMSSZ.json
  ```

### Aggregate into 15-second windows (optional)

This step checks window-level volume behaviour, separately from swap-level
validation.

```bash
PYTHONPATH=. python <private-window-aggregator> \
  --samples-csv <private-validation-input> \
  --input-dir <private-capture-output> \
  --output-path <private-capture-output>/<private-window-report>
```

Expected output:

- The output file:

  ```text
  <private-capture-output>/<private-window-report>
  ```

- Structure:

| Key | Contents |
| :-- | :-- |
| `meta` | generated_at_utc, window size, sample counts |
| `windows[]` | one 15-second bucket per (pool_id, window_start): `pool_id`, `dex_type`, `window_start`, `window_end`, `swap_count`, `total_volume_usd`, `swaps[]` |
| `missing_samples[]` | CSV rows with no matching JSON |

The aggregator uses the same 15-second alignment logic as
`VolumeCalculator._align_to_15s`: it floors timestamps to the nearest
15-second boundary.

## Verification

### Swap fields against Solscan

For a given sample:

1. Locate the JSON:

```bash
ls <private-capture-output> | grep <sigprefix>
```

2. Extract the key fields with `jq`:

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

3. Open the matching `*_swap_summary_and_balances.txt` in
   `<private-explorer-comparison-inputs>` and check:

| JSON fields | Must match in the Solscan capture |
| :-- | :-- |
| direction, `input_token` / `output_token` | the BUY/SELL story |
| `input_amount_ui` / `output_amount_ui` | the “Swap … for …” line |
| `pool_coin_after` / `pool_pc_after`, converted to UI with the decimals | the pool vault `Balance After` values in the Token Balance Change section |

### Window aggregates (optional)

In `<private-capture-output>/<private-window-report>`, check that:

- `meta.samples_with_json` equals the number of samples you care about;
- for each window of interest, `swap_count` and the `swaps[]` list match
  your expectations (e.g. 1 swap for a single-sample window);
- if `volume_usd` is populated at the swap level, `total_volume_usd` is the
  sum across `swaps[].volume_usd`.

## Rollback

None is needed: every step is read-only and only generates files under the
operator's private capture output. To remove the generated JSONs:

```bash
rm <private-capture-output>/*.json
rm <private-capture-output>/<private-window-report>
```

## Troubleshooting

| Symptom | Cause | Remedy |
| :-- | :-- | :-- |
| `getTransaction returned no data for signature ...` | Signature typo, or the transaction is not yet available on the configured RPC endpoint. | Re-copy the signature from Solscan with the copy button. Update the `signature` in `<private-validation-input>` and, if needed, in the header line of the corresponding `*_swap_summary_and_balances.txt`. |
| Inspector JSON written, but V4 reserves do not match Solscan | Older code without the `postTokenBalances` V4 reserves fix. | Use a commit that includes `fix: correct raydium v4 post-swap reserves`, then re-run the inspector for the affected signatures. |
| Aggregator reports `samples_missing_json > 0` | JSON for some signatures was not generated: the inspector was not run or failed. | Re-run the inspector loop and confirm that each failing signature decodes without RPC errors. |

## References

- [KB – V4 reserves](../knowledge/pricing_and_liquidity/raydium_v4_reserve_semantics_831c3c440ae84aa6.md)
- Coverage and validation evidence: private artifacts, withheld.
