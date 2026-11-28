---
id: 77de00780efeb0e8
alias: "jelly useless bulk bulb twelve inject"
kind: runbook
title: "Fresh PumpSwap Dense Slice Pull Runbook"
created: 2026-05-11
updated: '2026-11-28'
doc_status: final
summary: "Reusable operator runbook for pulling new Fresh PumpSwap ML Lab dense slices from prod DB with explicit source-table fields, target matrices, validation, and gotchas."
tags: [runbook, ml-lab, fresh-pumpswap, dense-pull, prod-db]
---

# Fresh PumpSwap dense slice pull

This runbook creates a new immutable Fresh PumpSwap ML Lab dense dataset
slice from rows already in the production database. It follows the Pull F
pattern: define chunk windows, prepare pool lists, export the raw dense-source
tables, materialize `dense_grid_15s_v1`, compute `r_realizable_60s_v2` and
validate provenance.

By default, the result is a standalone raw, dense and target artifact in the ML Lab
dataset root, `dev/ml_lab/datasets/<dataset_id>/`. Artifact paths in the
source contract are relative to that root. The canonical example is `fresh_pumpswap_pull_f_v1`.

## Preconditions

- Run every command from the repo root, `<repo-root>`, with the existing repo
  virtualenv, `.venv`.
- `.env` / `DATABASE_URL` points at the intended read source.
- The production DB already contains the desired `pools`, `pool_timeseries`
  and `volume_windows_15s` rows.

## Out of scope

Do not use this runbook to backfill chain or API history, including any
Helius/API refill. It reads only rows already in the DB. Also out of scope:

- Label import, manual review, model training, scorer output, sidecar
  packages, backtests and strategy-runtime output.
- Changes to earlier pulls such as `fresh_pumpswap_pull_ad_v1` or
  `fresh_pumpswap_pull_e_v1`.
- Exact hard-gate replay without an explicit discovery/init sidecar (see
  "Hard-gate replay" below).

## Naming

Use one spelling for each name:

| Name | Form |
| :-- | :-- |
| Prose name | `Pull A-D`, `Pull E`, `Pull F`, `Pull G`, etc. |
| Artifact ID | `pull_ad`, `pull_e`, `pull_f`, `pull_g`, etc. |
| Dataset ID | `fresh_pumpswap_pull_<letter>_v1`, for example `fresh_pumpswap_pull_f_v1` |
| Config module | `dev/ml_lab/lib/fresh_pumpswap_pull_<letter>.py` |
| Dataset spec | `dev/ml_lab/specs/datasets/fresh_pumpswap_pull_<letter>_v1.yaml` |
| Population view | `fresh_pumpswap_pull_<letter>_population_v1` |
| Chunk export IDs | `pull_<letter>_<YYYYMMDD>`, or a precise variant such as `pull_f_20260509_post_0300` |

Do not invent a second spelling such as `pull_a_d`, `pull_abcd` or
`fresh_pumpswap_pull_a_d_v1`.

## Source contract

### Population membership

The population comes from the `pools` table:

```sql
SELECT pool_address, created_time
FROM pools
WHERE program_id = 'pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA'
  AND created_time >= :population_start_ts
  AND created_time < :population_end_ts
ORDER BY pool_address;
```

Artifacts:

- `population_inputs/<population_view_id>/chunk_pool_lists/<export_id>.csv`
- `population_inputs/<population_view_id>/chunk_membership_audit/<export_id>.csv`
- `population_inputs/<population_view_id>/chunk_manifest.json`
- `exports/<export_id>/membership_oracle.csv`
- `exports/<export_id>/raw/pool_membership/data.parquet`

### Pool metadata

- **Table:** `pools`, filtered by `pool_address = ANY(:chunk_pool_addresses)`.
- **Required columns:** `pool_address`, `program_id`, `token1_address`,
  `token1_account`, `token2_address`, `token2_account`, `main_token_mint`,
  `settlement_mint`, `base_mint`, `quote_mint`, `created_time`, `status`,
  `status_changed_at`, `potentially_established`, `creator`, `created_at`,
  `updated_at`, `last_collection_ts`.
- **Artifact:** `exports/<export_id>/raw/pool_metadata/data.parquet`.

### Closed-window activity

- **Table:** `volume_windows_15s`, filtered by
  `pool_id = ANY(:chunk_pool_addresses)`, `window_start >= :export_start_ts`
  and `window_start < :export_end_ts`.
- **Required source columns:** `pool_id` as `pool_address`, `window_start`,
  `window_end`, `swap_count`, `unique_traders`, `volume_usd`,
  `buy_volume_usd`, `sell_volume_usd`, `closing_price`.
- **Columns the exporter adds:** `volume_window_present`,
  `swap_count_source`, `unique_traders_source`, `volume_usd_source`.
- **Artifact:**
  `exports/<export_id>/raw/windows_15s_grid_source/by_pool/<pool>.parquet`.

This is the canonical dense 15s activity source. Missing sparse
`volume_windows_15s` rows become default-zero dense rows.

### Pool state

- **Table:** `pool_timeseries`, filtered by
  `pool_address = ANY(:chunk_pool_addresses)`,
  `timestamp >= :export_start_ts - interval '24 hours'` and
  `timestamp <= :export_end_ts`.
- **Required source columns:** `pool_address`, `timestamp`,
  `token1_price_vs_token2`, `token2_price_vs_token1`, `liquidity_usd`,
  `volume_24h`, `transaction_count_24h`, `lifecycle_stage`, `created_at`,
  `slot`, `tx_count_15s`, `unique_traders_15s`, `base_reserve_raw`,
  `quote_reserve_raw`, `collection_method`, `volume_15s_usd`,
  `buy_volume_15s_usd`, `sell_volume_15s_usd`, `unique_traders_24h`,
  `new_traders_15s`.
- **Artifact:** `exports/<export_id>/raw/pool_timeseries/by_pool/<pool>.parquet`.

The `pool_timeseries.*_15s` fields hold snapshot/live collector state, not
canonical closed-window activity. The exporter renames them in dense
artifacts:

| Source column | Dense artifact column |
| :-- | :-- |
| `tx_count_15s` | `pt_tx_count_15s_snapshot` |
| `unique_traders_15s` | `pt_unique_traders_15s_snapshot` |
| `volume_15s_usd` | `pt_volume_15s_usd_snapshot` |
| `buy_volume_15s_usd` | `pt_buy_volume_15s_usd_snapshot` |
| `sell_volume_15s_usd` | `pt_sell_volume_15s_usd_snapshot` |
| `new_traders_15s` | `pt_new_traders_15s_snapshot` |

### Dense representation

The derived representation is `dense_grid_15s_v1`, written to:

- `exports/<export_id>/representations/dense_grid_15s_v1/data/by_pool/<pool>.parquet`
- `exports/<export_id>/representations/dense_grid_15s_v1/manifest.json`

It is built at a 15s cadence. Dense windows come from
`windows_15s_grid_source`, and state is joined via `asof_lte_window_end`.
`liquidity_usd_locf` comes from `pool_timeseries.liquidity_usd`. Canonical
activity columns come from `volume_windows_15s`, not from the snapshot
fields.

### Target matrix

- **Default target recipe:**
  `dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml`.
- **Artifacts:**
  `exports/<export_id>/target_matrices/r_realizable_60s_v2/data/targets.parquet`
  and `exports/<export_id>/target_matrices/r_realizable_60s_v2/manifest.json`.
- **Default target columns:** `pool_address`, `r_realizable_60s_at_2min`,
  `r_realizable_60s_at_3min`, `r_realizable_60s_at_5min`.

Terminology:

- `r_realizable(t3)[60sec]` means `r_realizable_60s_at_3min`.
- The `60s` in `r_realizable_60s_v2` is the persistence window, not a T+60
  entry cutoff.
- A T+45 target needs a sibling recipe/output column. It needs no wider pull
  if the export horizon covers the first 60 minutes.

## Before you start

Check the worktree before adding files:

```bash
git status --short
```

Unrelated dirty files are allowed; do not edit or revert them.

Inspect the current dataset precedents:

```bash
find dev/ml_lab/datasets -maxdepth 1 -type d -name 'fresh_pumpswap_pull*' | sort
sed -n '1,220p' dev/ml_lab/lib/fresh_pumpswap_pull_e.py
sed -n '1,180p' dev/ml_lab/specs/datasets/fresh_pumpswap_pull_e_v1.yaml
```

Choose and document the dataset ID, population view ID, population window
ID, chunk export IDs, population start/end per chunk, export horizon policy,
expected pool counts, and any intentional exclusions or blackout windows.

Stop if:

- the source DB is not the intended DB;
- the slice overlaps known-bad blackout windows without an explicit reason;
- the pool-count preflight moves materially and nobody has reviewed why;
- a target/scorer/label phase has been mixed into the raw dense pull.

## Procedure

### Create the config module and dataset spec

Each pull has its own config module, which declares `DATASET_ID`,
`POPULATION_VIEW_ID`, `POPULATION_WINDOW_ID` and the chunk list, and its own
dataset spec. Pulls A-D and E through J already exist as
`dev/ml_lab/lib/fresh_pumpswap_pull_<id>.py` and
`dev/ml_lab/specs/datasets/fresh_pumpswap_pull_<id>_v1.yaml`. For a new pull,
copy the most recent pair and change the IDs, the population window and the
chunks.

The examples in this runbook use Pull G. Its config module, abridged to the
first chunk, from `dev/ml_lab/lib/fresh_pumpswap_pull_g.py`:

```python
"""Fresh PumpSwap Pull G standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_g_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_g_population_v1"
POPULATION_WINDOW_ID = "full_may_11_to_15_utc"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_g_20260511",
        population_start_ts=datetime(2026, 5, 11, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 12, 0, 0, 0, tzinfo=timezone.utc),
    ),
    # ... one chunk per UTC day, through pull_g_20260515
)
```

Its dataset spec, `dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml`,
with `source_bundle.kind = prod_db_dense_15s_v1`:

```yaml
schema_version: v1
title: Fresh PumpSwap Pull G Dataset
dataset_id: fresh_pumpswap_pull_g_v1
membership_oracle_path: dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1/population_inputs/fresh_pumpswap_pull_g_population_v1/chunk_pool_lists
source_bundle:
  kind: prod_db_dense_15s_v1
  closed_window_source: volume_windows_15s
  state_source: pool_timeseries
  state_join_policy: asof_lte_window_end
horizon: pull_g_t2_t3_t5_to_60m
required_source_tables:
  - pool_metadata
  - pool_timeseries
  - windows_15s_grid_source
export_ids:
  - pull_g_20260511
  - pull_g_20260512
  - pull_g_20260513
  - pull_g_20260514
  - pull_g_20260515
default_export_id: pull_g_20260511
representation_ids:
  - dense_grid_15s_v1
default_representation_id: dense_grid_15s_v1
freeze_policy:
  live_data_boundary: freeze_only
  immutable_exports: true
  offline_after_freeze: true
```

### Run the plan-only smoke

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_dense_pull_data_readiness.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --dataset-spec dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml \
  --statement-timeout 5min \
  --plan-only
```

| Output | Expected |
| :-- | :-- |
| `dataset_id` | matches the config and spec |
| `chunk_count` | matches the planned chunk count |
| each `export_start_ts` | the population start, floored to a 15s boundary |
| each `export_end_ts` | `population_end_ts + 3600s`, aligned to a 15s boundary |
| `source_bundle_kind` | `prod_db_dense_15s_v1` |

### Prepare pool lists

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/prepare_dense_pull_pool_lists.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --statement-timeout 5min
```

Expected:

- `Prepared dense Pull pool lists for <N> pools across <K> chunks.`
- `dev/ml_lab/datasets/<dataset_id>/population_inputs/<population_view_id>/chunk_manifest.json`
  exists.
- Per-chunk counts match the approved preflight or are explicitly explained.

Inspect the manifest:

```bash
sed -n '1,180p' dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1/population_inputs/fresh_pumpswap_pull_g_population_v1/chunk_manifest.json
```

### Pull each chunk

Run the chunks one at a time. This keeps failures easy to isolate and
preserves immutable export semantics.

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_dense_pull_data_readiness.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --dataset-spec dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml \
  --target-recipe dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml \
  --statement-timeout 5min \
  --reuse-existing-pool-lists \
  --only-export-id <export_id> \
  --skip-summary
```

Expected per chunk:

- the export under `exports/<export_id>/` holds the raw membership, metadata,
  windows and pool-timeseries artifacts, the dense representation and the
  target matrix;
- the inline pre/post dense activity contract passes with no warnings;
- row counts are plausible against the preflight.

> [!WARNING]
> Never delete a successful export just to make a command rerunnable. Do not
> rerun a completed chunk until you have decided whether its existing export
> should remain immutable.

If a failed run left a partial export, confirm that it is incomplete, then
remove only that chunk export directory:

```bash
rm -rf dev/ml_lab/datasets/<dataset_id>/exports/<export_id>
```

### Write the summary

After all chunks pass:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_dense_pull_data_readiness.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --dataset-spec dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml \
  --target-recipe dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml \
  --statement-timeout 5min \
  --reuse-existing-pool-lists \
  --summary-only
```

Expected: `dev/ml_lab/datasets/<dataset_id>/standalone_readiness_summary.json`,
with one `validation_outputs` entry per chunk, a summary-level chunk manifest,
and the row counts, source provenance, representation parameters and target
null reasons.

## Verify

Run full spec validation:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs
```

Run dense activity validation for every chunk:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_dense_activity_contract.py \
  --dataset-spec dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml \
  --dataset fresh_pumpswap_pull_g_v1 \
  --export <export_id> \
  --representation-id dense_grid_15s_v1
```

Inspect the target columns:

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import pandas as pd

base = Path("dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1/exports")
for path in sorted(base.glob("*/target_matrices/r_realizable_60s_v2/data/targets.parquet")):
    frame = pd.read_parquet(path)
    print(path)
    print(list(frame.columns), len(frame))
    print("t3 non-null", int(frame["r_realizable_60s_at_3min"].notna().sum()))
PY
```

Inspect the summary provenance:

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
import json

summary = json.loads(
    Path("dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1/standalone_readiness_summary.json").read_text()
)
for output in summary["validation_outputs"]:
    provenance = output["source_provenance"]
    print(output["export_id"])
    print("  closed_window_source:", provenance["closed_window_source"])
    print("  state_source:", provenance["state_source"])
    print("  unique_traders_15s:", provenance["canonical_activity_columns"]["unique_traders_15s"])
    print("  target null reasons:", output["target_all_null_reason_counts"])
PY
```

Expected provenance:

- `closed_window_source = volume_windows_15s`
- `state_source = pool_timeseries`
- `state_join_policy = asof_lte_window_end`
- `canonical_activity_columns.unique_traders_15s = volume_windows_15s.unique_traders`
- snapshot columns renamed under `pt_*_snapshot`

Check that the pull created no out-of-scope artifact families:

```bash
find dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1 \
  \( -name label_sources -o -name review_queues -o -name research_views -o -name scorer_outputs -o -name sidecar_packages -o -name backtests -o -name strategy_outputs -o -name model_outputs \) \
  -print
```

Expected: no output, unless a later phase explicitly created those artifacts.

Accept the slice when every step above has passed for every chunk, the pool
counts are approved, `standalone_readiness_summary.json` points canonical
activity to `volume_windows_15s`, the target null reasons are documented
rather than silently ignored, and no label, scorer, sidecar or backtest
artifacts were created.

## Troubleshooting

| Symptom | Cause and fix |
| :-- | :-- |
| `ModuleNotFoundError: No module named 'dev'` | The script ran without the repo root on `PYTHONPATH`. Run from the repo root with `PYTHONPATH=.`. |
| `validate_specs.py --path dev/ml_lab/specs/datasets/<file>.yaml` fails with `NotADirectoryError` | The validator expects a spec tree directory, not a single YAML file. Run `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`. |
| `Decimal precision out of range [1, 76]` while writing Parquet | Prod DB numeric/Decimal values can exceed pyarrow decimal precision. The current exporter normalizes Decimal object columns to exact strings before Parquet. If this recurs on a new surface, add the same boundary normalization before `to_parquet`. |
| Pandas warning about object dtype `.ffill()` in `liquidity_usd_locf` | State values were read as object/string. Dense materialization should coerce `liquidity_usd` with `pd.to_numeric(..., errors="coerce")` before LOCF. |
| `FileExistsError` for an export root | The immutable export already exists, or a failed run left a partial directory. If the export succeeded, do not rerun. If it is partial, inspect it, delete only `dev/ml_lab/datasets/<dataset_id>/exports/<export_id>`, then rerun that chunk. |
| Pool count drift | The prod DB changed, or the window selection differs from the approved plan. Stop, compare `chunk_manifest.json` against the expected window/count table, and document any accepted deviation. |
| Many `no_fresh_pool_timeseries_rows_in_target_horizon` rows | The target horizon lacks fresh state rows, often near tail windows or source outages. Inspect `target_all_null_reason_counts`, the affected pools and late-day tails. Do not trim the dataset silently; create a documented variant if needed. |
| Raw windows appear missing | You are looking under representation paths instead of raw source paths. Inspect `raw/windows_15s_grid_source/by_pool/`, not only `representations/dense_grid_15s_v1/data/by_pool/`. |

## Hard-gate replay

The core dense pull does not include every field that exact G0/G1 hard-gate
replay needs.

Most first-three-minute activity, price and liquidity features can be derived
from `dense_grid_15s_v1`, including `buy_pressure_3m_closed`,
`closing_price_step_07_closed`, `return_3m_closed`,
`volume_usd_max_3m_closed`, `unique_traders_15s_max_3m_closed`, and the
active-window count and swap-count CV features.

Exact hard-gate replay also needs launch/init metadata:

- the earliest `pool_discovery_log` row per pool;
- `init_base_amount` and `init_quote_amount`;
- quote token decimals and the derived `init_quote_sol`;
- provenance for the earliest-row policy and missing-init counts.

If exact hard-gate simulation is required, add it as a separate
rule-simulation sidecar. Do not add `pool_discovery_log` to the core dense raw
shape without updating the dataset contract.

## Code and references

- `dev/ml_lab/lib/dense_pull.py` — dense pull helpers
- `dev/ml_lab/lib/prod_dense_15s_export.py` — prod dense exporter
- `dev/ml_lab/lib/representations.py` — dense representation materializer
- `dev/ml_lab/lib/targets.py` — target materializer
- `dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml` — target
  recipe
- `dev/ml_lab/lib/fresh_pumpswap_pull_f.py` — Pull F config
- `dev/ml_lab/specs/datasets/fresh_pumpswap_pull_f_v1.yaml` — Pull F dataset
  spec
- `dev/ml_lab/datasets/fresh_pumpswap_pull_f_v1/` — Pull F dataset
- `dev/ml_lab/datasets/fresh_pumpswap_pull_e_v1/standalone_readiness_summary.json`
  — Pull E readiness precedent
- Pull F plan: private evidence, withheld
