---
id: f5d6e435dd55476a
kind: kb
title: "Backfill Run Analysis Artifacts (EDA-light) — Factsheet and Provenance"
created: 2026-01-11
updated: 2026-11-28
domain: technical
subsystem: research_backfill_and_validation
doc_role: reference
canon_status: current
summary: "Factsheet for the EDA-light run-analysis artifacts (HTML dashboards, YAML summaries) generated for Helios backfill runs."
tags: [backfill, eda, factsheet, provenance, dashboard]
projects: [project_helios]
code_paths:
  - helios/backfill/
links:
  - rel: see_also
    id: a64feeb8db9f4dd8
    note: "Training backfill dataset factsheet (what the dataset is)"
  - rel: see_also
    id: c69a5fd2bd214574
    note: "ENABLE_PIPELINE_WRITE_META (why some runs cannot be selected by run_id in DB)"
---

# Backfill run analysis artifacts (EDA-light)

The "EDA-light" run-analysis artifacts are HTML dashboards and YAML summaries
generated for Helios backfill runs. This factsheet complements the dataset
factsheet (@doc[a64feeb8db9f4dd8]) and does not redefine the dataset.

The analyzer, `<private-backfill-analyzer>`, is not distributed.

## What the artifacts are

They provide:

- quick sanity checks (shape, coverage, parity);
- reviewer-friendly HTML dashboards: a run-level index page linking the pool
  pages, and a per-pool "one pager" with metadata, checks and charts;
- the CSV slices the HTML uses: per-pool `windows.csv` (15s windows) and,
  optionally, per-pool `swaps.csv` (swap events).

They are not the training dataset export; the private training Parquet and
feature tables are not distributed. Nor do they replace a reproducible DB
snapshot: they read from the DB at generation time.

## Inputs

The analyzer always needs a `--run-id` and a `--run-dir`:

- `--run-id`: 16-hex id, used to locate the run folder and, when available,
  the DB provenance rows;
- `--run-dir`: the concrete private run folder.

From `run_manifest.yaml` in `--run-dir` it reads:

- `duration_minutes` (e.g. 4320);
- the per-pool list and `creation_time_utc` (the CSV inception time);
- `pipeline_write_meta_enabled`, which decides how rows are selected (see
  [Row selection](#row-selection)).

It reads Postgres directly through `AppConfig().DATABASE_URL`:

- `pools` — metadata on pool pages;
- `volume_windows_15s` — 15s windows, for charts and shape checks;
- `swap_transactions` — swap parity checks and the optional swap CSV/HTML;
- `pool_timeseries` — liquidity chart and the timeseries coverage check;
- `pipeline_write_meta` — selecting run rows, only if
  `pipeline_write_meta_enabled=true`.

If `HELIUS_API_KEY` is configured, pool pages make best-effort calls to the
Helius Enhanced API token metadata endpoint to show nicer token names and
symbols. This affects display only; DB reads do not change.

## Row selection

How to read the results depends on the mode set in `run_manifest.yaml`:

- **Mode A: `pipeline_write_meta_enabled=true` (exact run-row attribution).**
  `pipeline_write_meta` selects exactly which `volume_windows_15s` and
  `swap_transactions` rows belong to the run, by joining on the key
  components captured at write time.
- **Mode B: `pipeline_write_meta_enabled=false` (manifest and time-range
  fallback).** With meta disabled, which is common for large backfills, the
  DB has no native "rows by run-id" attribution. The analyzer takes the pool
  list from `run_manifest.yaml` and a per-pool time window from
  `floor_15s(creation_time_utc)` to
  `creation_time_utc + duration_minutes (+15s guard)`, then selects rows by
  `(pool_id, timestamp/window_start)` time-range filters.

Mode B assumes the DB holds no other writes for the same pool and time range.
For the training dataset, purge/preflight and pinned pool membership ensured
this.

## Outputs

Outputs go to `{run_dir}/analysis/` by default. Two variants were generated
in practice:

- `analysis_light_no_swaps/` — run with `--skip-swaps`;
- `analysis_light_swaps_10/` — run with `--max-pools 10`, swaps loaded,
  parity checks enabled.

Each output directory contains:

- `index.html` — run-level landing page listing pools and their check status
- `run_summary.yaml` — machine-readable run analysis summary (manifest + pool
  summaries)
- `pools/<pool_id>/report.html` — per-pool "one pager"
- `pools/<pool_id>/summary.yaml` — per-pool analysis payload
- `pools/<pool_id>/charts/*.html` — interactive Plotly charts
- `pools/<pool_id>/windows.csv` — the 15s windows slice the charts use

With swap events enabled (`--include-swap-events`) and swaps loaded, each pool
also gets `pools/<pool_id>/swaps.csv` and `pools/<pool_id>/swaps_events.html`
(a tabular swap browser).

## Checks

Each pool page, and `index.html`, shows:

- **15s window shape** — verifies `window_end - window_start == 15s`;
- **Timeseries coverage** — verifies that a `pool_timeseries` row exists for
  each run window end (best-effort);
- **swap_count / closing_price / unique_traders / volume_usd parity** —
  compares `volume_windows_15s` with values derived by regrouping
  `swap_transactions` into windows.

| Status | Meaning |
| :-- | :-- |
| **OK** | the check passed |
| **CHECK/FAIL** | potential data or interpretation mismatch; review the pool page, which prints mismatch counts |
| **SKIP** | swap parity checks were skipped because swaps were not loaded (e.g. the analyzer ran with `--skip-swaps`) |

## Reproduce

All pools, windows and timeseries only (fastest; swap parity shows SKIP):

```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --skip-swaps \
  --output-dir <private-output-dir>
```

A small sample per run with swap parity checks (recommended for validation):

```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --max-pools 10 \
  --output-dir <private-output-dir>
```

Deep-debug swap tables (can be large):

```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --max-pools 3 \
  --include-swap-events \
  --swap-events-html-limit 2000 \
  --swap-events-preview-rows 50
```

## References

- Dataset factsheet: @doc[a64feeb8db9f4dd8]
- Dataset EDA and feature-engineering guidance: not distributed
- Backfill plan and run ids: not distributed
- Meta behaviour: @doc[c69a5fd2bd214574]
