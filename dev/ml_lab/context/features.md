---
id: f84debb2a5f8f1d2
alias: "weapon hungry uncover episode monitor trouble"
kind: note
title: "ML Lab Feature Contract"
created: 2026-04-06
updated: 2026-11-28
status: active
summary: "Feature-frame immutability and preprocessing contract rules for the ML lab workspace."
---

# Feature contract

Rules for ML lab feature frames: immutability, preprocessing, and the column
contracts of the dense-grid-derived feature families.

## Immutability and preprocessing

- Feature frames are immutable artifacts with source export and
  representation lineage.
- Immutability stops at materialization-safe preprocessing; it does not mean
  every declared preprocessing step has already been applied.
- The feature spec is the only user-authored preprocessing authority.
- Preprocessing classes are:
  - `materialization-safe`: may run when the feature frame is built.
  - `train-fit-only`: must wait for the singular stage-runtime preprocessing
    boundary.
  - `unsupported`: fail closed until explicitly added.

| Setting | Meaning |
| :-- | :-- |
| `imputation: none` | Preserve missing values exactly as emitted by the feature frame. |
| `imputation: zero` | Fill missing feature values with `0.0` during feature-frame materialization. |
| `imputation: median` | Fit per-column medians on the stage fit population only, and apply those medians unchanged to the relevant prediction population. |
| `normalize: true` | Z-score standardization after imputation, using train-only means and standard deviations. |

`columns_with_missing` records truthful post-materialization missingness on
the feature manifest.

## Prod DB dense activity

- For new prod DB dense pulls, canonical 15s activity features
  (`swap_count_15s`, `unique_traders_15s`, `volume_15s_usd`,
  `buy_volume_15s_usd`, and `sell_volume_15s_usd`) must come from closed
  `volume_windows_15s` rows via `windows_15s_grid_source`. `pool_timeseries`
  15s snapshot fields are retained only as `pt_*_snapshot` audit columns.
- Before retraining on a prod dense export, run
  `validate_dense_activity_contract.py` after export and again after
  dense-grid materialization with `--representation-id`, so source mixing is
  caught before feature frames are built.

## Cutoff family: `trader_cohort_snapshot_t15_v1`

- `trader_cohort_snapshot_t15_v1` is the richer immutable
  dense-grid-derived cutoff family for relational experiments. Its stable
  ordered columns are `liquidity_usd_locf`, `swap_count_15s`,
  `unique_traders_15s`, `unique_traders_24h`, `volume_15s_usd`,
  `buy_volume_15s_usd`, and `sell_volume_15s_usd`.
- The current seven-column path depends on the source bundle preserving
  side-volume fields from `volume_windows_15s` into
  `windows_15s_grid_source`. Dense-grid materialization then restores the
  canonical `*_15s_usd` surface for feature-frame build and downstream K-means
  runs.
- It is ordinary immutable feature work. It does not persist learned scaling,
  K-means state, FAISS state, trajectory vectors, or sidecar payloads.

## Trajectory family: `behavior_trajectory_t15_v1`

- `behavior_trajectory_t15_v1` is the richer immutable dense-grid-derived
  short trajectory family for FAISS work. Its flattening contract is
  channel-major over `price_state`, `liquidity_usd_locf`, `swap_count_15s`,
  `volume_15s_usd`, and `unique_traders_15s`, with `step_00` as the oldest
  retained 15-second point and `step_03` as the cutoff-aligned point.
- Hybrid trajectory feature frames may append already-supported snapshot or
  trailing-window columns, but only after the full canonical trajectory block.
  The leading trajectory block must remain grouped by channel, contiguous as
  `step_00..step_NN`, and in the canonical channel-major order for the known
  behavior-trajectory family.
- It is ordinary immutable feature work. It persists only frozen
  dense-grid-derived values plus truthful missingness, not FAISS indices,
  retrieval outputs, learned scaling, or sidecar state.

## Dense-grid summary-stat appends

The supported append surface is intentionally narrow and t15-only:
`return_15m`, `realized_vol_15s_mad_preT15`,
`jump_95p_abs_return_15s_preT15`, `max_drawdown_preT15`, `buy_pressure_15m`,
`buy_pressure_last120s`, `net_buy_volume_usd_15m`, `ofi_reversal_count`,
`liquidity_change_ratio_15m`, `liquidity_growth_rate_last_5m`, and
`volume_liquidity_ratio_15m`.

| Summary kind | Source columns, in order |
| :-- | :-- |
| Price path | `closing_price`, then `price_base_per_token` |
| Order flow | raw dense-grid `buy_volume_usd` and `sell_volume_usd` buckets first; the canonical `*_15s_usd` surface only as a compatibility fallback |
| Liquidity | `liquidity_usd_locf`, then `liquidity_usd` |

Reserve-derived dense-grid summaries remain unsupported on the current frozen
export. `base_reserve_raw` and `quote_reserve_raw` are present as columns on
`dense_grid_15s_v1` pool files but materially unavailable in practice: the
current export scan shows `0` non-null rows for both fields.
