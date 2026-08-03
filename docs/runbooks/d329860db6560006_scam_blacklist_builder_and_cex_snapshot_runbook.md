---
id: d329860db6560006
alias: spring equip lock hole gas adapt
kind: runbook
title: "Scam Blacklist Builder and CEX Snapshot Runbook"
created: 2026-04-28
updated: 2026-05-11
status: active
summary: "Operator runbook for resolving pool creators, refreshing the local Solana CEX snapshot from Dune, and running the offline scam blacklist builder with checkpoints, budgets, and live console visibility."
tags: [runbook, scam-gate, blacklist, dune, helius, operations]
links:
  - rel: see_also
    id: c151ad3c469820d9
    note: "Curated knowledge base entrypoint"
  - rel: see_also
    id: cec36d1001334399
    note: "In-house token security checks background"
anchors:
  - id: 8d42c5e63867407f
    key: procedure
    heading: "3. Procedure"
  - id: 4274da86e27f4cc8
    key: verification
    heading: "4. Verification"
  - id: 8d4ff2ea8bb3462f
    key: troubleshooting
    heading: "6. Troubleshooting"
---

# Runbook - Scam Blacklist Builder and CEX Snapshot

## 0. Overview

**Summary:**  
Use this runbook when you want to refresh the local exchange-wallet termination set from Dune and then run the offline scam blacklist builder against a seed-wallet CSV. The intended operator loop is periodic and offline: refresh the CEX snapshot every few days, then run blacklist probes or real versioned writes as needed.

**Scope:**  
Applies to local operator use of:
- `python -m helios.scripts.resolve_pool_creators`
- `python -m helios.scripts.refresh_cex_wallets_from_dune`
- `python -m helios.scripts.scam_blacklist_builder`

It covers creator-wallet extraction from pool lists, blacklist dry-runs, deep resumable traversals, and real DB writes into `scam_blacklist` plus `scam_blacklist_provenance`.

**Prerequisites:**  
- Repo virtualenv available at `.venv/`
- `HELIUS_API_KEY` present for blacklist builds
- `DUNE_API_KEY` present for CEX snapshot refreshes
- `DATABASE_URL` present for non-dry-run blacklist writes
- Seed CSV available, usually `dev/local/scam_seeds.csv`
- Pool CSV available when using the creator helper

**Non-goals:**  
- Maintaining a canonical global exchange-wallet registry in-repo
- Live per-request blacklist evaluation
- Revisiting broader ML-lab scam labeling logic

---

## 1. Safety & Pre-checks

- Start with `--dry-run` unless you are intentionally writing a new blacklist version.
- Use a new `--version` string for each meaningful real build. Only use `--replace-version` when you explicitly want to rebuild an existing version.
- Refresh the local Dune snapshot before long blacklist runs so exchange termination does not lean only on live Helius identity lookups.
- For deep traversals, always enable checkpointing and at least one budget guardrail.
- The default transfer backend is `get-transfers-by-address`, which is cleaner
  and cheaper for current transfer history but currently exposes only the most
  recent one year of transfers.
- The builder now refuses DB writes for partial or budget-exhausted runs. That is intentional safety behavior, not a failure to work around.

Abort the run if:
- `identity_lookup_failures` is non-zero on a probe run
- `run_status=budget_exhausted` and you expected a full build
- the graph size is growing faster than expected and you have not set budgets

---

## 2. Preparation

### 2.1 Pool creator helper CSV contract

The pool-creator helper accepts either:
- a header row using `pool_address`, `pool`, `pool_id`, or `address`
- or a headerless CSV where the first column is the pool address

Example:

```csv
pool_address
9uW2T9C7HhNQfSx4examplePool11111111111111111111111
```

Run it like this:

```bash
./.venv/bin/python -m helios.scripts.resolve_pool_creators \
  --pools dev/local/pools.csv \
  --out dev/local/pool_creators.csv
```

Expected output CSV:

```csv
pool_address,creator_wallet
9uW2T9C7HhNQfSx4examplePool11111111111111111111111,CreatorWa11etExamp1e11111111111111111111111111
```

Operational notes:
- the helper uses Helius `getTransactionsForAddress` in chronological order when available
- if that RPC method is unavailable for the key or plan, it falls back to slower signature pagination
- unresolved pools are still written with a blank `creator_wallet`; details go to stderr summary/progress output

### 2.2 Seed CSV contract

The blacklist builder accepts either:
- a header row using `wallet_address`, `address`, `wallet`, or `seed_wallet`
- or a headerless CSV where the first column is the wallet address

Extra columns are ignored by the builder, so a local sheet like this is fine:

```csv
wallet_address,notes
SeedWa11etExamp1e1111111111111111111111111111,"example seed wallet"
```

### 2.3 CEX wallet inputs

By default, blacklist runs merge:
- tracked fallback list: `config/cex_hot_wallets.toml`
- local generated snapshot: `dev/local/cex_hot_wallets.toml` when present

If you pass one or more `--cex-wallets` flags, those explicit paths replace the default pair.

### 2.4 Console visibility

The builder uses a live console monitor automatically:
- rich TUI panel when stderr is a TTY and `rich` is available
- plain-text status lines otherwise
- `--no-progress` disables live progress output

### 2.5 Optional per-run request smoothing

If you want a long blacklist run to be gentler on Helius without changing the
traversal semantics, the CLI now exposes optional per-run pacing controls:

- `--wallet-api-rps <N>` caps Helius Wallet/Enhanced API requests per second,
  including identity calls
- `--rpc-rps <N>` caps Helius RPC requests per second

Operational note:
- the default transfer backend is now `get-transfers-by-address`, so
  `--rpc-rps` paces transfer-history pages and `--wallet-api-rps` still paces
  Wallet Identity / Enhanced API calls
- the script now defaults to `--wallet-api-rps 15` because that setting was
  heuristically validated against a concurrently running pipeline without a
  dramatic slowdown on the builder side
- checkpointing and hard budgets still matter because rate shaping controls
  burstiness, not graph size

### 2.6 Optional local CSV snapshots for first-run exploration

If you want a first blacklist run to avoid DB writes entirely while still
leaving behind continuously refreshed artifacts, the CLI also supports:

- `--csv-output-dir <DIR>` to write:
  - `scam_blacklist_serving.csv`
  - `scam_blacklist_provenance.csv`
- when checkpointing is enabled, those CSVs refresh on each checkpoint write
- the CLI also writes a final CSV snapshot from the returned build result
- this pairs naturally with `--dry-run` for overnight exploratory runs

### 2.7 Transfer backend selection

The builder supports:

- `--transfer-backend get-transfers-by-address` as the default backend
- `--transfer-backend wallet-api` as the legacy fallback

`get-transfers-by-address` uses Helius RPC transfer history with server-side
native SOL, amount, direction, and pagination filters. It costs less per page
than the legacy Wallet API transfer endpoint and avoids the local parsing work
that used to happen after broad Wallet API pages came back.

Retention caveat:
- `getTransfersByAddress` currently exposes only the most recent one year of
  transfer history.
- Use `--transfer-backend wallet-api` for older historical rebuilds or when you
  need to compare against a legacy run contract.

---

## 3. Procedure

### 3.1 Resolve creator wallets from pool addresses

1. **Action:** Resolve the creator wallets for a candidate pool list.

   ```bash
   ./.venv/bin/python -m helios.scripts.resolve_pool_creators \
     --pools dev/local/pools.csv \
     --out dev/local/pool_creators.csv
   ```

   **Expected:** Progress lines on stderr and an output CSV with `pool_address,creator_wallet`.

2. **Action:** Review unresolved rows, then use the creator wallets you trust as blacklist seeds.

   **Expected:** Resolved creator wallets can be copied directly into `dev/local/scam_seeds.csv` with optional notes.

### 3.2 Refresh the local Dune-backed CEX snapshot

3. **Action:** Run a dry refresh first.

   ```bash
   ./.venv/bin/python -m helios.scripts.refresh_cex_wallets_from_dune --dry-run
   ```

   **Expected:** Summary lines including `source=dune:cex.addresses`, `chain=solana`, `exchange_wallets=<N>`, and a `dune_execution_id=...`.

4. **Action:** Write the refreshed local snapshot.

   ```bash
   ./.venv/bin/python -m helios.scripts.refresh_cex_wallets_from_dune
   ```

   **Expected:** `dev/local/cex_hot_wallets.toml` exists and includes top-level metadata plus an `addresses = [...]` list.

### 3.3 Run a shallow blacklist probe

5. **Action:** Start with a shallow dry-run against the current seeds.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version probe-2026-04-28-h2 \
     --max-hops 2 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --dry-run
   ```

   **Expected:** A quick summary with non-zero `blacklist_wallets` and `provenance_rows`, plus `wrote_to_db=False`.

### 3.4 Run a deeper resumable probe

6. **Action:** For deeper exploratory runs, enable checkpointing, budgets, and live progress.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version probe-2026-04-28-h10 \
     --max-hops 10 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --checkpoint-path dev/local/scam_blacklist_builder.checkpoint.json \
     --checkpoint-interval-seconds 30 \
     --max-wallets-per-seed 500 \
     --max-edges-per-wallet 25 \
     --dry-run
   ```

   **Expected:** Live status updates during the run plus a final summary including:
   - `run_status=completed` or `run_status=budget_exhausted`
   - `checkpoint_path=...`
   - `checkpoints_written=<N>`
   - `seed_stat[...]` lines
   - `hop_stat[...]` lines

### 3.4a Run a first overnight CSV-only exploration

6a. **Action:** For the first long run, prefer checkpoint-backed CSV snapshots and skip DB writes.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version <snapshot-version> \
     --max-hops 35 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --max-edges-per-wallet 12 \
     --checkpoint-path dev/local/scam_blacklist_overnight.checkpoint.json \
     --checkpoint-interval-seconds 15 \
     --csv-output-dir dev/local/scam_blacklist_exports \
     --dry-run
   ```

   **Expected:** Live status updates plus continuously refreshed local CSV artifacts:
   - `dev/local/scam_blacklist_exports/scam_blacklist_serving.csv`
   - `dev/local/scam_blacklist_exports/scam_blacklist_provenance.csv`
   - `wrote_to_db=False`

   **Notes:** The CSV snapshots are refreshed from the checkpoint state, so use
   `--checkpoint-path` whenever you want periodic CSV updates instead of only a
   final export.

### 3.5 Resume an interrupted or budget-bounded run

7. **Action:** Resume from a checkpoint when the traversal contract is unchanged.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version probe-2026-04-28-h10 \
     --max-hops 10 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --resume-from dev/local/scam_blacklist_builder.checkpoint.json \
     --max-wallets-per-seed 500 \
     --max-edges-per-wallet 25 \
     --dry-run
   ```

   **Expected:** The summary reports `resumed_from_checkpoint=True`.

   **Notes:** Resume validation is strict by design. If the checkpoint does not match the builder contract, the run fails closed instead of silently continuing with mixed settings. The transfer backend is part of that contract.

### 3.6 Write a real blacklist version

8. **Action:** Once the probe looks healthy, run the real write.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version 2026-04-28-v1 \
     --max-hops 10 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --checkpoint-path dev/local/scam_blacklist_builder.checkpoint.json \
     --max-wallets-per-seed 500 \
     --max-edges-per-wallet 25 \
     --replace-version
   ```

   **Expected:** Final summary ends with `wrote_to_db=True` and `write_result=serving:<N>,provenance:<N>,replaced:<bool>`.

   **Notes:** If the build stops on a budget or otherwise remains partial, the runner intentionally skips the DB write.

### 3.7 Run an older historical rebuild with the legacy backend

9. **Action:** Use the legacy Wallet API transfer backend when you need a
   historical rebuild that may depend on transfer history outside the current
   `getTransfersByAddress` retention window.

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version historical-rebuild-YYYY-MM-DD \
     --max-hops 10 \
     --min-sol 1.0 \
     --transfer-backend wallet-api \
     --checkpoint-path dev/local/scam_blacklist_builder_wallet_api.checkpoint.json \
     --max-wallets-per-seed 500 \
     --max-edges-per-wallet 25 \
     --dry-run
   ```

   **Expected:** Summary reports `transfer_backend=wallet-api` and an empty
   `transfer_retention_window_days=` field.

---

## 4. Verification

### 4.1 Snapshot refresh checks

- `source=dune:cex.addresses`
- `chain=solana`
- `exchange_wallets=<N>` is non-zero
- `output_path=dev/local/cex_hot_wallets.toml`

### 4.2 Blacklist build checks

Healthy probe signals:
- `identity_lookup_failures=0`
- `transfer_backend=get-transfers-by-address` for current/default runs, or
  `transfer_backend=wallet-api` for an intentional legacy historical rebuild
- `transfer_retention_window_days=365` on the default backend, reminding you
  that the provider currently exposes the most recent one year of transfer
  history
- `pages_fetched` is plausible for the graph size
- `exchange_terminations` is non-zero on larger traversals or climbs over time
- `qualifying_sol_transfers` is meaningfully lower than `transfers_examined`
  on legacy Wallet API runs; with `get-transfers-by-address`, server-side
  amount and SOL filters make `threshold_filtered_transfers` and
  `transfers_examined` backend-sensitive rather than directly comparable
- `transfer_fetch_failures=0` is ideal, but non-zero no longer kills the whole
  run; the builder now skips those wallets and continues

Healthy real-write signals:
- `run_status=completed`
- `wrote_to_db=True`
- `write_result=...` present

### 4.3 Exit codes

- `0`: success
- `1`: generic failure
- `2`: blacklist version conflict
- `3`: build finished without a DB write because the run was partial or budget-exhausted
- `130`: operator interrupt (`Ctrl+C`)

---

## 5. Rollback

- If only the local Dune snapshot changed, rollback is simple:
  1. remove or replace `dev/local/cex_hot_wallets.toml`
  2. rerun the blacklist build using either the fallback tracked file only or a fresh regenerated snapshot

- If a real blacklist version write needs replacement:
  1. rerun the builder with the same `--version`
  2. use corrected inputs plus `--replace-version`

- There is no destructive in-place mutation path inside the runbook beyond deliberate version replacement.

---

## 6. Troubleshooting

- **`cex wallet refresh failed: Dune API key is required ...`**  
  Cause: `DUNE_API_KEY` is missing.  
  Remedy: add it to `.env` or pass `--api-key`.

- **`blacklist build failed: Helius API key is required ...`**  
  Cause: `HELIUS_API_KEY` is missing.  
  Remedy: add it to `.env` or pass `--api-key`.

- **`run_status=budget_exhausted` with `wrote_to_db=False`**  
  Cause: a configured hard budget was hit.  
  Remedy: inspect `budget_stop=...`, then either raise the relevant budget or tighten the graph with a stricter `--min-sol`, lower `--max-hops`, or a lower `--max-edges-per-wallet`.

- **Resume fails immediately with a checkpoint mismatch error**  
  Cause: the checkpoint was created under a different traversal contract.  
  Remedy: resume only with the same seed set, traversal knobs, and transfer
  backend, or start a fresh checkpoint.

- **No rich TUI appears**  
  Cause: stderr is not attached to a TTY, or `rich` could not initialize.  
  Remedy: run in an interactive terminal. Plain-text progress lines are the intended fallback.

- **Identity failures appear on a deep probe**  
  Cause: Helius identity lookup failed for one or more exchange checks.  
  Remedy: refresh the Dune snapshot first, then retry. If failures persist, treat the probe as untrusted until they return to zero.

- **`transfer_fetch_failures` is non-zero or the TUI logs `Skipped wallet ... after transfer fetch failed ...`**
  Cause: Helius Wallet API exhausted retries for one or more wallet transfer pages, often due to transient `5xx` or a pathological wallet-history response.
  Remedy: inspect the skipped-wallet count and continue the exploratory run if the count is small. Checkpoint-backed resumes remember skipped wallets, so the same bad wallet will not repeatedly kill the run.

- **A default run appears to miss old historical edges**
  Cause: `getTransfersByAddress` currently exposes only one year of transfer
  history.
  Remedy: rerun the investigation with `--transfer-backend wallet-api` and a
  fresh checkpoint when older history matters.

---

## 7. Operator Tuning Notes

- `--min-sol` defaults to `1.0`. Raise it when the graph is too noisy or when you want to suppress low-value fund-splitting edges.
- `--transfer-backend get-transfers-by-address` is the current default for
  fresh/current runs. Use `wallet-api` deliberately for older historical
  rebuilds or provider parity diagnosis.
- `--max-wallets-per-seed` and `--max-total-wallets` are safe-boundary stops checked after a wallet finishes processing, not exact per-edge ceilings.
- Pair any wallet-count budget with `--max-edges-per-wallet` when you want tighter containment.
- Refresh the Dune CEX snapshot every few days. The blacklist traversal is now designed around periodic offline refreshes rather than assuming a fully live exchange-classification path.

---

## 8. References

- [Top-level README](../../README.md)
- [Knowledge Base Entry Point](../knowledge/c151ad3c469820d9_kb_curated_entrypoint.md)
- [In-House Token Security Checks](../knowledge/cec36d1001334399_kb_inhouse_security_checks.md)
- [Blacklist builder CLI](../../helios/scripts/scam_blacklist_builder.py)
- [Dune refresh CLI](../../helios/scripts/refresh_cex_wallets_from_dune.py)
- [Blacklist traversal core](../../helios/scam_gate/blacklist_builder.py)
- [Console monitor](../../helios/scam_gate/console_monitor.py)
- [Static and generated CEX wallet snapshots](../../helios/scam_gate/cex_wallets.py)
