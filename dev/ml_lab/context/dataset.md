---
id: 3e5b4e233de85e7a
alias: "dinner surprise match knock magnet dial"
kind: note
title: "ML Lab Dataset Contract"
created: 2026-04-06
updated: 2026-11-28
status: active
summary: "Dataset and freeze-boundary rules for the ML lab workspace."
---

# Dataset contract

These rules govern dataset specs and the freeze boundary in the ML lab
workspace.

- A dataset spec defines the frozen membership, horizon, source tables, and
  allowed export IDs.
- Freeze is the only live-data boundary. Downstream work must operate on
  frozen local artifacts only.
- Derived representations stay tied to one export lineage; do not mix exports
  implicitly.

## Source bundles

| Spec value | Consumed by | Rules |
| :-- | :-- | :-- |
| `source_bundle.kind: local_backfill_visual_charts` | `freeze_dataset.py` | Remains the historical file-driven backfill path. |
| `source_bundle.kind: prod_db_dense_15s_v1` | `export_prod_dense_15s.py` | Must use `volume_windows_15s` for closed 15s activity plus `pool_timeseries` only for as-of state. |

For prod dense exports, `pool_timeseries` 15s snapshot activity fields are
audit-only and must be renamed to `pt_*_snapshot`. Canonical dense-grid fields
such as `unique_traders_15s` must be restored from the closed window table.
