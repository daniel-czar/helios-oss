---
id: 77de00780efeb0e8
alias: "jelly useless bulk bulb twelve inject"
kind: runbook
title: "Fresh PumpSwap Dense Slice Pull Runbook"
created: 2026-05-11
updated: 2026-05-11
status: ready
summary: "Reusable operator runbook for pulling new Fresh PumpSwap ML Lab dense slices from prod DB with explicit source-table fields, target matrices, validation, and gotchas."
tags: [runbook, ml-lab, fresh-pumpswap, dense-pull, prod-db]
---

# Runbook - Fresh PumpSwap Dense Slice Pull

## 0. Overview

**Summary:**
Use this runbook to create a new immutable Fresh PumpSwap ML Lab dense dataset slice from the production DB. It captures the Pull F pattern: define chunk windows, prepare pool lists, export raw dense-source tables, materialize `dense_grid_15s_v1`, compute `r_realizable_60s_v2`, and validate provenance.

**Scope:**

- Repo root: `<repo-root>`
- ML Lab dataset root: `dev/ml_lab/datasets/<dataset_id>/`
- Source: existing prod DB rows only
- Default dataset shape: standalone raw/dense/target artifact, no labels or scorer packages
- Canonical example: `fresh_pumpswap_pull_f_v1`

**Prerequisites:**

- Use the existing repo virtualenv: `.venv`
- Run commands from repo root.
- `.env` / `DATABASE_URL` must point at the intended read source.
- The production DB must already contain the desired `pools`, `pool_timeseries`, and `volume_windows_15s` rows.
- Do not use this runbook to backfill chain/API history. It reads what is already in the DB.

**Non-goals:**

- No Helius/API refill.
- No label import, manual review, model training, scorer output, sidecar package, backtest, or strategy-runtime output.
- No mutation of earlier pulls such as `fresh_pumpswap_pull_ad_v1` or `fresh_pumpswap_pull_e_v1`.
- No exact hard-gate replay unless an explicit discovery/init sidecar is added.

## 1. Naming

Use this convention consistently:

- Prose name: `Pull A-D`, `Pull E`, `Pull F`, `Pull G`, etc.
- Artifact ID form: `pull_ad`, `pull_e`, `pull_f`, `pull_g`, etc.
- Dataset ID: `fresh_pumpswap_pull_<letter>_v1`, for example `fresh_pumpswap_pull_f_v1`.
- Config module: `dev/ml_lab/lib/fresh_pumpswap_pull_<letter>.py`
- Dataset spec: `dev/ml_lab/specs/datasets/fresh_pumpswap_pull_<letter>_v1.yaml`
- Population view: `fresh_pumpswap_pull_<letter>_population_v1`
- Chunk export IDs: `pull_<letter>_<YYYYMMDD>` or a precise variant such as `pull_f_20260509_post_0300`.

Do not invent a second spelling like `pull_a_d`, `pull_abcd`, or `fresh_pumpswap_pull_a_d_v1`.

## 2. Source Contract

### Population Membership

Source table:

- `pools`

Selection:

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

### Pool Metadata

Source table:

- `pools`

Filter:

- `pool_address = ANY(:chunk_pool_addresses)`

Required columns:

- `pool_address`
- `program_id`
- `token1_address`
- `token1_account`
- `token2_address`
- `token2_account`
- `main_token_mint`
- `settlement_mint`
- `base_mint`
- `quote_mint`
- `created_time`
- `status`
- `status_changed_at`
- `potentially_established`
- `creator`
- `created_at`
- `updated_at`
- `last_collection_ts`

Artifact:

- `exports/<export_id>/raw/pool_metadata/data.parquet`

### Closed-Window Activity

Source table:

- `volume_windows_15s`

Filter:

- `pool_id = ANY(:chunk_pool_addresses)`
- `window_start >= :export_start_ts`
- `window_start < :export_end_ts`

Required source columns:

- `pool_id` as `pool_address`
- `window_start`
- `window_end`
- `swap_count`
- `unique_traders`
- `volume_usd`
- `buy_volume_usd`
- `sell_volume_usd`
- `closing_price`

Exporter-added columns:

- `volume_window_present`
- `swap_count_source`
- `unique_traders_source`
- `volume_usd_source`

Artifact:

- `exports/<export_id>/raw/windows_15s_grid_source/by_pool/<pool>.parquet`

Important: this is the canonical dense 15s activity source. Missing sparse `volume_windows_15s` rows become default-zero dense rows.

### Pool State

Source table:

- `pool_timeseries`

Filter:

- `pool_address = ANY(:chunk_pool_addresses)`
- `timestamp >= :export_start_ts - interval '24 hours'`
- `timestamp <= :export_end_ts`

Required source columns:

- `pool_address`
- `timestamp`
- `token1_price_vs_token2`
- `token2_price_vs_token1`
- `liquidity_usd`
- `volume_24h`
- `transaction_count_24h`
- `lifecycle_stage`
- `created_at`
- `slot`
- `tx_count_15s`
- `unique_traders_15s`
- `base_reserve_raw`
- `quote_reserve_raw`
- `collection_method`
- `volume_15s_usd`
- `buy_volume_15s_usd`
- `sell_volume_15s_usd`
- `unique_traders_24h`
- `new_traders_15s`

Artifact:

- `exports/<export_id>/raw/pool_timeseries/by_pool/<pool>.parquet`

Important: `pool_timeseries.*_15s` fields are snapshot/live collector state, not canonical closed-window activity. The exporter renames them in dense artifacts:

- `tx_count_15s` -> `pt_tx_count_15s_snapshot`
- `unique_traders_15s` -> `pt_unique_traders_15s_snapshot`
- `volume_15s_usd` -> `pt_volume_15s_usd_snapshot`
- `buy_volume_15s_usd` -> `pt_buy_volume_15s_usd_snapshot`
- `sell_volume_15s_usd` -> `pt_sell_volume_15s_usd_snapshot`
- `new_traders_15s` -> `pt_new_traders_15s_snapshot`

### Derived Representation

Representation:

- `dense_grid_15s_v1`

Artifacts:

- `exports/<export_id>/representations/dense_grid_15s_v1/data/by_pool/<pool>.parquet`
- `exports/<export_id>/representations/dense_grid_15s_v1/manifest.json`

Build contract:

- 15s cadence
- dense windows from `windows_15s_grid_source`
- state joined via `asof_lte_window_end`
- `liquidity_usd_locf` from `pool_timeseries.liquidity_usd`
- canonical activity columns from `volume_windows_15s`, not from snapshot fields

### Target Matrix

Default target recipe:

- `dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml`

Artifacts:

- `exports/<export_id>/target_matrices/r_realizable_60s_v2/data/targets.parquet`
- `exports/<export_id>/target_matrices/r_realizable_60s_v2/manifest.json`

Default target columns:

- `pool_address`
- `r_realizable_60s_at_2min`
- `r_realizable_60s_at_3min`
- `r_realizable_60s_at_5min`

Terminology:

- `r_realizable(t3)[60sec]` means `r_realizable_60s_at_3min`.
- The `60s` in `r_realizable_60s_v2` is the persistence window, not a T+60 entry cutoff.
- A T+45 target would require a sibling recipe/output column, but not a wider pull if the export horizon covers the first 60 minutes.

## 3. Pre-Checks

Check the current worktree before adding files:

```bash
git status --short
```

Dirty unrelated files are allowed, but do not edit or revert them.

Inspect current dataset precedents:

```bash
find dev/ml_lab/datasets -maxdepth 1 -type d -name 'fresh_pumpswap_pull*' | sort
sed -n '1,220p' dev/ml_lab/lib/fresh_pumpswap_pull_e.py
sed -n '1,180p' dev/ml_lab/specs/datasets/fresh_pumpswap_pull_e_v1.yaml
```

Choose and document:

- dataset ID
- population view ID
- population window ID
- chunk export IDs
- population start/end per chunk
- export horizon policy
- expected pool counts
- intentional exclusions or blackout windows

Abort if:

- the source DB is not the intended DB
- the slice overlaps known-bad blackout windows without an explicit reason
- pool-count preflight moves materially and nobody has reviewed why
- a target/scorer/label phase has been mixed into the raw dense pull

## 4. Create Config And Dataset Spec

Create a new config module:

```python
"""Fresh PumpSwap Pull G standalone continuation config."""

from __future__ import annotations

from datetime import datetime, timezone

from dev.ml_lab.lib.dense_pull import DensePullChunk
from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT

DATASET_ID = "fresh_pumpswap_pull_g_v1"
POPULATION_VIEW_ID = "fresh_pumpswap_pull_g_population_v1"
POPULATION_WINDOW_ID = "<short-window-id>"
PROGRAM_ID = PUMPSWAP_AMM_PROGRAM_DEFAULT

CHUNKS: tuple[DensePullChunk, ...] = (
    DensePullChunk(
        export_id="pull_g_YYYYMMDD",
        population_start_ts=datetime(2026, 5, 12, 0, 0, 0, tzinfo=timezone.utc),
        population_end_ts=datetime(2026, 5, 13, 0, 0, 0, tzinfo=timezone.utc),
    ),
)
```

Create a dataset spec:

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
  - pull_g_YYYYMMDD
default_export_id: pull_g_YYYYMMDD
representation_ids:
  - dense_grid_15s_v1
default_representation_id: dense_grid_15s_v1
freeze_policy:
  live_data_boundary: freeze_only
  immutable_exports: true
  offline_after_freeze: true
```

## 5. Plan-Only Smoke

Run:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/run_dense_pull_data_readiness.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --dataset-spec dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml \
  --statement-timeout 5min \
  --plan-only
```

Expected:

- `dataset_id` matches the config and spec.
- `chunk_count` matches the planned chunk count.
- each `export_start_ts` is the population start floored to a 15s boundary.
- each `export_end_ts` is `population_end_ts + 3600s` aligned to a 15s boundary.
- `source_bundle_kind` is `prod_db_dense_15s_v1`.

## 6. Prepare Pool Lists

Run:

```bash
PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/prepare_dense_pull_pool_lists.py \
  --chunks-module dev.ml_lab.lib.fresh_pumpswap_pull_g \
  --statement-timeout 5min
```

Expected:

- `Prepared dense Pull pool lists for <N> pools across <K> chunks.`
- `dev/ml_lab/datasets/<dataset_id>/population_inputs/<population_view_id>/chunk_manifest.json` exists.
- per-chunk counts match the approved preflight or are explicitly explained.

Inspect:

```bash
sed -n '1,180p' dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1/population_inputs/fresh_pumpswap_pull_g_population_v1/chunk_manifest.json
```

## 7. Run Chunk Pulls

Run chunks one at a time. This keeps failures easy to isolate and preserves immutable export semantics.

Template:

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

- raw membership, metadata, windows, and pool-timeseries are written
- dense representation is written
- target matrix is written
- inline pre/post dense activity contract passes with no warnings
- row counts are plausible against the preflight

Do not rerun a completed chunk without first deciding whether the existing export should remain immutable. If a failed run left a partial export, remove only that chunk export directory after confirming it is incomplete:

```bash
rm -rf dev/ml_lab/datasets/<dataset_id>/exports/<export_id>
```

Never delete a successful export just to make a command rerunnable.

## 8. Write Summary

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

Expected:

- `dev/ml_lab/datasets/<dataset_id>/standalone_readiness_summary.json`
- one `validation_outputs` entry per chunk
- summary-level chunk manifest
- row counts, source provenance, representation parameters, and target null reasons

## 9. Validation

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

Inspect target columns:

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

Inspect summary provenance:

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
- snapshot columns are renamed under `pt_*_snapshot`

Check no accidental artifact families:

```bash
find dev/ml_lab/datasets/fresh_pumpswap_pull_g_v1 \
  \( -name label_sources -o -name review_queues -o -name research_views -o -name scorer_outputs -o -name sidecar_packages -o -name backtests -o -name strategy_outputs -o -name model_outputs \) \
  -print
```

Expected: no output, unless a later phase explicitly created those artifacts.

## 10. Acceptance Checklist

- [ ] Config module exists and declares the intended `DATASET_ID`, `POPULATION_VIEW_ID`, `POPULATION_WINDOW_ID`, and chunk list.
- [ ] Dataset spec exists and uses `source_bundle.kind = prod_db_dense_15s_v1`.
- [ ] Plan-only smoke passes.
- [ ] Pool-list preparation passes and counts are approved.
- [ ] Every chunk export exists under `exports/<export_id>/`.
- [ ] Raw membership, metadata, windows-grid, and pool-timeseries artifacts exist.
- [ ] Dense representation exists for every chunk.
- [ ] Target matrix exists for every chunk.
- [ ] `standalone_readiness_summary.json` exists.
- [ ] Full spec validation passes.
- [ ] Dense activity contract passes for every chunk.
- [ ] Summary provenance points canonical activity to `volume_windows_15s`.
- [ ] Target null reasons are documented and not silently ignored.
- [ ] No label/scorer/sidecar/backtest artifacts were created by the raw dense pull.

## 11. Troubleshooting

**`ModuleNotFoundError: No module named 'dev'`**
Cause: script invoked without repo root on `PYTHONPATH`.
Remedy: run from repo root with `PYTHONPATH=.`.

**`validate_specs.py --path dev/ml_lab/specs/datasets/<file>.yaml` fails with `NotADirectoryError`**
Cause: validator expects a spec tree directory, not an individual YAML file.
Remedy: run `PYTHONPATH=. .venv/bin/python dev/ml_lab/scripts/validate_specs.py --path dev/ml_lab/specs`.

**`Decimal precision out of range [1, 76]` while writing parquet**
Cause: prod DB numeric/Decimal values can exceed pyarrow decimal precision.
Remedy: current exporter normalizes Decimal object columns to exact strings before Parquet. If this recurs on a new surface, add the same boundary normalization before `to_parquet`.

**Pandas warning about object dtype `.ffill()` in `liquidity_usd_locf`**
Cause: state values were read as object/string.
Remedy: dense materialization should coerce `liquidity_usd` with `pd.to_numeric(..., errors="coerce")` before LOCF.

**`FileExistsError` for an export root**
Cause: immutable export already exists or a failed run left a partial directory.
Remedy: if successful, do not rerun. If partial, delete only `dev/ml_lab/datasets/<dataset_id>/exports/<export_id>` after inspection, then rerun that chunk.

**Pool count drift**
Cause: prod DB changed or the window selection is different from the approved plan.
Remedy: stop, compare `chunk_manifest.json` against the expected window/count table, and document any accepted deviation.

**Many `no_fresh_pool_timeseries_rows_in_target_horizon` rows**
Cause: target horizon lacks fresh state rows, often near tail windows or source outages.
Remedy: inspect `target_all_null_reason_counts`, affected pools, and late-day tails. Do not trim the dataset silently; create a documented variant if needed.

**Raw windows appear missing**
Cause: looking under representation paths instead of raw source paths.
Remedy: inspect `raw/windows_15s_grid_source/by_pool/`, not only `representations/dense_grid_15s_v1/data/by_pool/`.

## 12. Hard-Gate Replay Sidecar

The core dense pull does not include all fields needed for exact G0/G1 hard-gate replay.

Most first-three-minute activity/price/liquidity features can be derived from `dense_grid_15s_v1`, including:

- `buy_pressure_3m_closed`
- `closing_price_step_07_closed`
- `return_3m_closed`
- `volume_usd_max_3m_closed`
- `unique_traders_15s_max_3m_closed`
- active-window counts and swap-count CV features

Exact hard-gate replay also needs launch/init metadata:

- earliest `pool_discovery_log` row per pool
- `init_base_amount`
- `init_quote_amount`
- quote token decimals
- derived `init_quote_sol`
- provenance for earliest-row policy and missing-init counts

If exact hard-gate simulation is required, add this as a separate rule-simulation sidecar. Do not smuggle `pool_discovery_log` into the core dense raw shape without updating the dataset contract.

## 13. References

- Pull F plan: private evidence withheld
- Pull F dataset: `dev/ml_lab/datasets/fresh_pumpswap_pull_f_v1/`
- Pull E readiness precedent: `dev/ml_lab/datasets/fresh_pumpswap_pull_e_v1/standalone_readiness_summary.json`
- Pull F config: `dev/ml_lab/lib/fresh_pumpswap_pull_f.py`
- Pull F dataset spec: `dev/ml_lab/specs/datasets/fresh_pumpswap_pull_f_v1.yaml`
- Dense pull helpers: `dev/ml_lab/lib/dense_pull.py`
- Prod dense exporter: `dev/ml_lab/lib/prod_dense_15s_export.py`
- Dense representation materializer: `dev/ml_lab/lib/representations.py`
- Target materializer: `dev/ml_lab/lib/targets.py`
- Target recipe: `dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml`
