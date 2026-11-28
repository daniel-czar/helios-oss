---
id: d329860db6560006
alias: spring equip lock hole gas adapt
kind: runbook
title: "Scam Blacklist Builder and CEX Snapshot Runbook"
created: 2026-04-28
updated: '2026-11-28'
doc_status: final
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
    heading: "Procedure"
  - id: 4274da86e27f4cc8
    key: verification
    heading: "Verification"
  - id: 8d4ff2ea8bb3462f
    key: troubleshooting
    heading: "Troubleshooting"
---

# Scam blacklist builder and CEX snapshot

This runbook refreshes the local exchange-wallet termination set from Dune,
then runs the offline scam blacklist builder against a seed-wallet CSV. The
operator loop is periodic and offline: refresh the CEX snapshot every few
days, then run blacklist probes or real versioned writes as needed. The
traversal is designed around these periodic offline refreshes rather than a
fully live exchange-classification path.

It covers local operator use of three commands:

- `python -m helios.scripts.resolve_pool_creators` extracts creator wallets
  from pool lists;
- `python -m helios.scripts.refresh_cex_wallets_from_dune` refreshes the CEX
  snapshot;
- `python -m helios.scripts.scam_blacklist_builder` runs blacklist dry-runs,
  deep resumable traversals and real database writes into `scam_blacklist`
  and `scam_blacklist_provenance`.

Out of scope: maintaining a canonical global exchange-wallet registry in the
repository, live per-request blacklist evaluation, and revisiting the broader
ML-lab scam labeling logic.

## Preconditions

- The repository virtualenv at `.venv/`.
- `HELIUS_API_KEY` for blacklist builds.
- `DUNE_API_KEY` for CEX snapshot refreshes.
- `DATABASE_URL` for blacklist writes that are not dry runs.
- A seed CSV, usually `dev/local/scam_seeds.csv`.
- A pool CSV, when you use the creator helper.

## Safety

- Start with `--dry-run` unless you intend to write a new blacklist version.
- Use a new `--version` string for each meaningful real build. Use
  `--replace-version` only when you explicitly want to rebuild an existing
  version.
- Refresh the local Dune snapshot before long blacklist runs, so exchange
  termination does not lean only on live Helius identity lookups.
- For deep traversals, always enable checkpointing and at least one budget
  guardrail.

Abort the run if:

- `identity_lookup_failures` is non-zero on a probe run;
- `run_status=budget_exhausted` and you expected a full build;
- the graph grows faster than expected and you have not set budgets.

## Inputs

### Pool CSV for the creator helper

The helper accepts either a header row that uses `pool_address`, `pool`,
`pool_id` or `address`, or a headerless CSV whose first column is the pool
address:

```csv
pool_address
9uW2T9C7HhNQfSx4examplePool11111111111111111111111
```

It writes one row per pool:

```csv
pool_address,creator_wallet
9uW2T9C7HhNQfSx4examplePool11111111111111111111111,CreatorWa11etExamp1e11111111111111111111111111
```

- The helper uses Helius `getTransactionsForAddress` in chronological order
  when available. If that RPC method is unavailable for the key or plan, it
  falls back to slower signature pagination.
- Unresolved pools are still written, with a blank `creator_wallet`. Details
  go to the stderr summary and progress output.

### Seed CSV

The blacklist builder accepts either a header row that uses
`wallet_address`, `address`, `wallet` or `seed_wallet`, or a headerless CSV
whose first column is the wallet address. It ignores extra columns, so a
local sheet like this works:

```csv
wallet_address,notes
SeedWa11etExamp1e1111111111111111111111111111,"example seed wallet"
```

### CEX wallet lists

By default, blacklist runs merge two lists:

- the tracked fallback list, `config/cex_hot_wallets.toml`;
- the local generated snapshot, `dev/local/cex_hot_wallets.toml`, when
  present.

One or more `--cex-wallets` flags replace this default pair with the explicit
paths.

## Options

### Transfer backends

| Option | Use |
| :-- | :-- |
| `--transfer-backend get-transfers-by-address` | The default, for fresh and current runs. |
| `--transfer-backend wallet-api` | The legacy fallback, for older historical rebuilds, provider parity diagnosis, or comparison against a legacy run contract. |

`get-transfers-by-address` uses Helius RPC transfer history with server-side
native SOL, amount, direction and pagination filters. It is cleaner and
cheaper for current transfer history: it costs less per page than the legacy
Wallet API transfer endpoint and avoids the local parsing work that used to
follow broad Wallet API pages.

`getTransfersByAddress` currently exposes only the most recent one year of
transfer history, so choose the legacy `wallet-api` backend deliberately when
older history matters.

### Request pacing

Two optional, per-run controls make a long blacklist run gentler on Helius
without changing the traversal semantics:

- `--wallet-api-rps <N>` caps Helius Wallet/Enhanced API requests per second,
  identity calls included.
- `--rpc-rps <N>` caps Helius RPC requests per second.

On the default backend, `--rpc-rps` paces transfer-history pages and
`--wallet-api-rps` paces Wallet Identity / Enhanced API calls. The script
defaults to `--wallet-api-rps 15`; that setting was validated heuristically
against a concurrently running pipeline, without a dramatic slowdown on the
builder side. Rate shaping controls burstiness, not graph size, so
checkpointing and hard budgets still matter.

### Traversal budgets

| Option | Behavior |
| :-- | :-- |
| `--min-sol` | Defaults to `1.0`. Raise it when the graph is too noisy or to suppress low-value fund-splitting edges. |
| `--max-wallets-per-seed`, `--max-total-wallets` | Safe-boundary stops, checked after a wallet finishes processing; they are not exact per-edge ceilings. |
| `--max-edges-per-wallet` | Pair it with any wallet-count budget for tighter containment. |

### CSV snapshots

With `--dry-run`, `--csv-output-dir <DIR>` lets a first blacklist run avoid
database writes entirely while still leaving continuously refreshed
artifacts. Only `--dry-run` prevents the database write. It writes:

- `scam_blacklist_serving.csv`
- `scam_blacklist_provenance.csv`
- `scam_blacklist_transfer_edges.csv`

With checkpointing enabled, the CSVs refresh on each checkpoint write. The
CLI also writes a final CSV snapshot from the returned build result. Use the
option with `--dry-run` for overnight exploratory runs.

### Console output

The builder starts a live console monitor automatically:

- a rich TUI panel when stderr is a TTY and `rich` is available;
- plain-text status lines otherwise.

`--no-progress` disables live progress output.

## Procedure

### Resolve creator wallets

1. Resolve the creator wallets for a candidate pool list:

   ```bash
   ./.venv/bin/python -m helios.scripts.resolve_pool_creators \
     --pools dev/local/pools.csv \
     --out dev/local/pool_creators.csv
   ```

   Expected: progress lines on stderr and an output CSV with
   `pool_address,creator_wallet`.

2. Review the unresolved rows, then use the creator wallets you trust as
   blacklist seeds. Resolved creator wallets can be copied directly into
   `dev/local/scam_seeds.csv`, with optional notes.

### Refresh the CEX snapshot

1. Run a dry refresh first:

   ```bash
   ./.venv/bin/python -m helios.scripts.refresh_cex_wallets_from_dune --dry-run
   ```

   Expected: summary lines including `source=dune:cex.addresses`,
   `chain=solana`, `exchange_wallets=<N>` and a `dune_execution_id=...`.

2. Write the refreshed local snapshot:

   ```bash
   ./.venv/bin/python -m helios.scripts.refresh_cex_wallets_from_dune
   ```

   Expected: `dev/local/cex_hot_wallets.toml` exists, with top-level metadata
   and an `addresses = [...]` list.

### Probe the blacklist

1. Start with a shallow dry run against the current seeds:

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version probe-2026-04-28-h2 \
     --max-hops 2 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --dry-run
   ```

   Expected: a quick summary with non-zero `blacklist_wallets` and
   `provenance_rows`, and `wrote_to_db=False`.

2. For deeper exploratory runs, enable checkpointing, budgets and live
   progress:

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

   Expected: live status updates during the run, then a final summary that
   includes:
   - `run_status=completed` or `run_status=budget_exhausted`
   - `checkpoint_path=...`
   - `checkpoints_written=<N>`
   - `seed_stat[...]` lines
   - `hop_stat[...]` lines

3. For the first long, overnight run, prefer checkpoint-backed CSV snapshots
   and skip database writes:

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

   Expected: live status updates, `wrote_to_db=False`, and continuously
   refreshed local CSV artifacts:
   - `dev/local/scam_blacklist_exports/scam_blacklist_serving.csv`
   - `dev/local/scam_blacklist_exports/scam_blacklist_provenance.csv`
   - `dev/local/scam_blacklist_exports/scam_blacklist_transfer_edges.csv`

   The CSV snapshots refresh from the checkpoint state, so pass
   `--checkpoint-path` whenever you want periodic CSV updates rather than only
   a final export.

### Resume a run

Resume from a checkpoint when the traversal contract is unchanged:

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

Expected: the summary reports `resumed_from_checkpoint=True`.

Resume validation is strict by design. If the checkpoint does not match the
builder contract, the run fails closed instead of silently continuing with
mixed settings. The transfer backend is part of that contract.

### Write a blacklist version

Once the probe looks healthy, run the real write:

   ```bash
   ./.venv/bin/python -m helios.scripts.scam_blacklist_builder \
     --seeds dev/local/scam_seeds.csv \
     --version 2026-04-28-v1 \
     --max-hops 10 \
     --min-sol 1.0 \
     --transfer-backend get-transfers-by-address \
     --checkpoint-path dev/local/scam_blacklist_builder.checkpoint.json \
     --max-wallets-per-seed 500 \
     --max-edges-per-wallet 25
   ```

This writes a new version, so it uses a fresh `--version` string. To rebuild
an existing version instead, add `--replace-version`; see
[Rollback](#rollback).

Expected: the final summary ends with `wrote_to_db=True` and
`write_result=serving:<N>,provenance:<N>,replaced:<bool>`.

The builder refuses database writes for partial or budget-exhausted runs: if
the build stops on a budget or otherwise remains partial, it skips the write.
This is intentional safety behavior; do not work around it.

### Rebuild older history with the legacy backend

When a historical rebuild may depend on transfer history outside the current
`getTransfersByAddress` retention window, use the legacy Wallet API transfer
backend:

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

Expected: the summary reports `transfer_backend=wallet-api` and an empty
`transfer_retention_window_days=` field.

## Verification

### Snapshot refresh

- `source=dune:cex.addresses`
- `chain=solana`
- `exchange_wallets=<N>` is non-zero
- `output_path=dev/local/cex_hot_wallets.toml`

### Blacklist build

A healthy probe shows:

- `identity_lookup_failures=0`;
- `transfer_backend=get-transfers-by-address` for current and default runs,
  or `transfer_backend=wallet-api` for an intentional legacy historical
  rebuild;
- `transfer_retention_window_days=365` on the default backend, the provider's
  current one-year window;
- `pages_fetched` plausible for the graph size;
- `exchange_terminations` non-zero on larger traversals, or climbing over
  time;
- on legacy Wallet API runs, `qualifying_sol_transfers` meaningfully lower
  than `transfers_examined`. With `get-transfers-by-address`, server-side
  amount and SOL filters make `threshold_filtered_transfers` and
  `transfers_examined` backend-sensitive rather than directly comparable;
- ideally `transfer_fetch_failures=0`. A non-zero count does not stop the
  run: the builder skips those wallets and continues.

A healthy real write shows `run_status=completed`, `wrote_to_db=True` and
`write_result=...`.

### Exit codes

| Code | Meaning |
| :-- | :-- |
| `0` | Success |
| `1` | Generic failure |
| `2` | Blacklist version conflict |
| `3` | Build finished without a DB write because the run was partial or budget-exhausted |
| `130` | Operator interrupt (`Ctrl+C`) |

## Rollback

- **Only the local Dune snapshot changed.** Remove or replace
  `dev/local/cex_hot_wallets.toml`, then rerun the blacklist build with either
  the tracked fallback file alone or a fresh regenerated snapshot.
- **A real blacklist version needs replacement.** Rerun the builder with the
  same `--version`, corrected inputs and `--replace-version`.

The runbook has no destructive in-place mutation path beyond deliberate
version replacement.

## Troubleshooting

| Symptom | Cause | Remedy |
| :-- | :-- | :-- |
| `cex wallet refresh failed: Dune API key is required ...` | `DUNE_API_KEY` is missing. | Add it to `.env` or pass `--api-key`. |
| `blacklist build failed: Helius API key is required ...` | `HELIUS_API_KEY` is missing. | Add it to `.env` or pass `--api-key`. |
| `run_status=budget_exhausted` with `wrote_to_db=False` | A configured hard budget was hit. | Inspect `budget_stop=...`, then either raise the relevant budget or tighten the graph with a stricter `--min-sol`, a lower `--max-hops` or a lower `--max-edges-per-wallet`. |
| Resume fails immediately with a checkpoint mismatch error | The checkpoint was created under a different traversal contract. | Resume only with the same seed set, traversal knobs and transfer backend, or start a fresh checkpoint. |
| No rich TUI appears | stderr is not attached to a TTY, or `rich` could not initialize. | Run in an interactive terminal. Plain-text progress lines are the intended fallback. |
| Identity failures appear on a deep probe | Helius identity lookup failed for one or more exchange checks. | Refresh the Dune snapshot first, then retry. If failures persist, treat the probe as untrusted until they return to zero. |
| `transfer_fetch_failures` is non-zero, or the TUI logs `Skipped wallet ... after transfer fetch failed ...` | Helius Wallet API exhausted retries for one or more wallet transfer pages, often because of a transient `5xx` or a pathological wallet-history response. | Inspect the skipped-wallet count and continue the exploratory run if the count is small. Checkpoint-backed resumes remember skipped wallets, so the same bad wallet does not repeatedly kill the run. |
| A default run appears to miss old historical edges | `getTransfersByAddress` currently exposes only one year of transfer history. | When older history matters, rerun the investigation with `--transfer-backend wallet-api` and a fresh checkpoint. |

## Code

- [Blacklist builder CLI](../../helios/scripts/scam_blacklist_builder.py)
- [Dune refresh CLI](../../helios/scripts/refresh_cex_wallets_from_dune.py)
- [Blacklist traversal core](../../helios/scam_gate/blacklist_builder.py)
- [Console monitor](../../helios/scam_gate/console_monitor.py)
- [Static and generated CEX wallet snapshots](../../helios/scam_gate/cex_wallets.py)

## See also

- [Top-level README](../../README.md)
- [Helios Canon Registry](../knowledge/project_and_strategy/canon_registry_c151ad3c469820d9.md)
- [In-House Token Security Checks](../knowledge/safety_and_quality_controls/inhouse_security_checks_cec36d1001334399.md)
