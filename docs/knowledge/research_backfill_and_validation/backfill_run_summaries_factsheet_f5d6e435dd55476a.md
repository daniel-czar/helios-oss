---
id: f5d6e435dd55476a
kind: kb
title: "Backfill Run Analysis Artifacts (EDA-light) — Factsheet and Provenance"
created: 2026-01-11
updated: 2026-08-03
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

# Knowledge Base – Backfill Run Analysis Artifacts (EDA-light) Factsheet

## 0. Overview

**Summary:** This factsheet documents the “EDA-light” run analysis artifacts generated for Helios backfill runs (HTML dashboards + YAML summaries), including what they do, what data they read, where outputs are written, and how to reproduce them. This is complementary to the dataset factsheet (@doc[a64feeb8db9f4dd8]) and does not redefine the dataset.

**Private analyzer:** `<private-backfill-analyzer>` (not distributed)

---

## 1. What These Artifacts Are (and Aren’t)

**These artifacts provide:**
- Quick sanity checks (shape/coverage/parity)
- Reviewer-friendly HTML dashboards:
  - run-level index page linking pool pages
  - per-pool “one pager” with metadata + checks + charts
- Exported CSV slices used by the HTML:
  - per-pool `windows.csv` (15s windows)
  - optionally per-pool `swaps.csv` (swap events)

**These artifacts are not:**
- The training dataset export itself; private training Parquet and feature
  tables are not distributed.
- A substitute for a reproducible DB snapshot (they read from the DB at generation time)

---

## 2. Inputs and Data Sources

### 2.1 Run identification and pool list
The analyzer always needs a `--run-id` and a `--run-dir`:
- `--run-id`: 16-hex id (used to locate the run folder and, when available, DB provenance rows)
- `--run-dir`: the concrete private run folder

It reads `run_manifest.yaml` from `--run-dir` to get:
- `duration_minutes` (e.g. 4320)
- the per-pool list and `creation_time_utc` (aka CSV inception time)
- `pipeline_write_meta_enabled` (critical for DB selection mode)

### 2.2 DB tables queried
The analyzer reads directly from Postgres using `AppConfig().DATABASE_URL`:
- `pools` (metadata used on pool pages)
- `volume_windows_15s` (15s windows; charts + shape checks)
- `swap_transactions` (swap parity checks + optional swap CSV/HTML)
- `pool_timeseries` (liquidity chart; timeseries coverage check)
- `pipeline_write_meta` (only if `pipeline_write_meta_enabled=true` for selecting run rows)

### 2.3 Token metadata (optional)
Pool pages try to show nicer token names/symbols. The script may perform best-effort calls to the Helius Enhanced API token metadata endpoint if `HELIUS_API_KEY` is configured. This affects display only; it does not change DB reads.

---

## 3. Row Selection Semantics (Important for Interpretation)

The analyzer has two modes depending on `run_manifest.yaml`:

### Mode A: `pipeline_write_meta_enabled=true` (exact run-row attribution)
`pipeline_write_meta` is used to select exactly which `volume_windows_15s` and `swap_transactions` rows belong to the run by joining on the key components captured at write time.

### Mode B: `pipeline_write_meta_enabled=false` (manifest + time-range fallback)
When meta is disabled (common for large backfills), there is no DB-native “rows by run-id” attribution. The analyzer falls back to:
- pool list from `run_manifest.yaml`
- per-pool time window:
  - start: `floor_15s(creation_time_utc)`
  - end: `creation_time_utc + duration_minutes (+15s guard)`
- then selects rows by `(pool_id, timestamp/window_start)` time-range filters.

**Assumption:** The DB is not mixing other writes for that same pool/time-range. For the training dataset, this was ensured by purge/preflight + pinned pool membership.

---

## 4. Outputs (Folder Structure and Files)

By default outputs go to `{run_dir}/analysis/`, but we generated two common variants:
- `analysis_light_no_swaps/` (ran with `--skip-swaps`)
- `analysis_light_swaps_10/` (ran with `--max-pools 10`, swaps loaded, parity checks enabled)

Each output directory contains:
- `index.html` — run-level landing page listing pools and their check status
- `run_summary.yaml` — machine-readable run analysis summary (manifest + pool summaries)
- `pools/<pool_id>/report.html` — per-pool “one pager”
- `pools/<pool_id>/summary.yaml` — per-pool analysis payload
- `pools/<pool_id>/charts/*.html` — interactive Plotly charts
- `pools/<pool_id>/windows.csv` — exported 15s windows slice used by charts

If swap events are enabled (`--include-swap-events`) and swaps are loaded:
- `pools/<pool_id>/swaps.csv`
- `pools/<pool_id>/swaps_events.html` (tabular swap browser)

---

## 5. Check Meanings (How to Read OK/CHECK/SKIP)

On each pool page (and in `index.html`) you’ll see:
- **15s window shape** — verifies `window_end - window_start == 15s`
- **Timeseries coverage** — verifies a `pool_timeseries` row exists for each run window end (best-effort)
- **swap_count / closing_price / unique_traders / volume_usd parity** — compares `volume_windows_15s` to values derived by regrouping `swap_transactions` into windows

Interpretation:
- **OK**: check passed
- **CHECK/FAIL**: potential data or interpretation mismatch (review the pool page; it prints mismatch counts)
- **SKIP**: swap parity checks were skipped because swaps were not loaded (e.g. analyzer run with `--skip-swaps`)

---

## 6. Repro Commands (Common)

All pools, windows/timeseries only (fastest; swap parity SKIP):
```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --skip-swaps \
  --output-dir <private-output-dir>
```

Small sample per run with swap parity checks (recommended for validation):
```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --max-pools 10 \
  --output-dir <private-output-dir>
```

Deep debug swap tables (can be large):
```bash
.venv/bin/python <private-backfill-analyzer> \
  --run-id <run_id> \
  --run-dir <private-run-dir> \
  --max-pools 3 \
  --include-swap-events \
  --swap-events-html-limit 2000 \
  --swap-events-preview-rows 50
```

---

## 7. References
- Dataset factsheet: @doc[a64feeb8db9f4dd8]
- Dataset EDA/feature engineering guidance: not distributed
- Backfill plan + run ids: not distributed
- Meta behavior: @doc[c69a5fd2bd214574]
