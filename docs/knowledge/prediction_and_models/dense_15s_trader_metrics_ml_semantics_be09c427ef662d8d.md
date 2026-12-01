---
id: be09c427ef662d8d
alias: "safe evolve antique tell glare shoot"
kind: kb
title: "Dense 15s Trader Metrics and ML Retraining Semantics"
created: 2026-05-01
updated: 2026-12-01
domain: technical
subsystem: prediction_and_models
doc_role: concept
canon_status: current
summary: "Explains the difference between pool_timeseries.unique_traders_15s and volume_windows_15s.unique_traders, and the implications for dense 15s ML retraining."
tags: [dense, ml, retraining, trader, volume, pool, timeseries]
projects: [project_helios]
code_paths:
  - helios/prediction/
  - helios/database/pipeline.py
links:
  - rel: see_also
    id: 10e6b76ed21644d2
    note: "Dense 15s ML frame assemble-on-read contract"
  - rel: see_also
    id: 11fc4557732f4570
    note: "Unique trader windows and HLL mechanics"
  - rel: see_also
    id: 2d548152c3f74999
    note: "RPC ingestion and 15s windowing notes"
anchors:
  - id: be09c427ef662d8d
    key: ml-implications
    heading: "Retraining implications"
---

# Dense 15 s trader metrics and ML retraining

For dense 15-second modelling, `volume_windows_15s.unique_traders` is the
closest persisted same-window trader count for a closed swap window.
`pool_timeseries.unique_traders_15s` is a snapshot-time live collector value;
do not read it as the unique-trader count for the same closed window as
`volume_windows_15s.swap_count`.

Read this before retraining or evaluating models that use `swap_count_15s`,
`volume_15s_usd`, `unique_traders_15s` or ratios derived from them. It covers
RPC-live and dense 15 s feature interpretation for PumpSwap/RPC-native
modelling. It does not replace the full dense-frame design doc, certify all
historical/backfill rows, or define the final promoted model feature set.

## Two surfaces, two contracts

| Surface | What it stores | Right for |
| :-- | :-- | :-- |
| `volume_windows_15s` | Sparse, swap-active closed-window aggregates keyed by `(pool_id, window_start)`: swaps, unique traders, volume, buy volume, sell volume, closing price | closed 15-second swap-window activity |
| `pool_timeseries` | Pool state snapshots, persisted when the live pipeline snapshots pool state and enriched by side collectors at persistence time | as-of pool state such as liquidity and state price |

The dense 15 s frame deliberately combines the two. Confusion arises when a
dense row takes swaps from `volume_windows_15s.swap_count` but traders from
`pool_timeseries.unique_traders_15s`: the two values can describe different
live windows.

A closed 15 s window is a wall-clock interval such as
`[12:27:45, 12:28:00)`. Its dense row has `grid_ts` at the right edge,
`grid_ts = 12:28:00`. A **same-window feature** takes numerator and
denominator from the same closed window, for example
`volume_windows_15s.unique_traders / volume_windows_15s.swap_count`. An
**as-of state feature** reads the latest snapshot at or before `grid_ts`,
for example liquidity, state price or a rolling 24h trader approximation.

The canonical same-window aggregate fields for that window are:

```sql
SELECT
  swap_count,
  unique_traders,
  volume_usd,
  buy_volume_usd,
  sell_volume_usd
FROM volume_windows_15s
WHERE pool_id = :pool_id
  AND window_start = '2026-05-01 12:27:45+00';
```

The dense row at `grid_ts = 12:28:00` should treat that row as its
closed-window activity source. The `pool_timeseries` row is different:

```sql
SELECT *
FROM pool_timeseries
WHERE pool_address = :pool_id
  AND timestamp <= '2026-05-01 12:28:00+00'
ORDER BY timestamp DESC
LIMIT 1;
```

That row is an as-of state snapshot, useful for liquidity, state price,
lifecycle stage and rolling state-like fields. It should not override a
present `volume_windows_15s.unique_traders` value when the ML feature means
"unique traders in the closed 15s swap window."

## How each count is produced

- **`volume_windows_15s.unique_traders`.** `VolumeCalculator` aggregates
  parsed swap transactions into 15-second windows. Within the current window
  it increments `swap_count`, the volume fields and the buy/sell splits, and
  collects `trader_wallet` values in an internal set. The persisted
  `unique_traders` is the size of that set for the closed window: the
  distinct trader wallets among its parsed swaps. Because it shares a row
  with `swap_count` and USD volume, it is the closest persisted field to
  on-chain swap activity for same-window modelling.
- **`pool_timeseries.unique_traders_15s`.** `PersistenceStage` enriches each
  pool state snapshot by asking the live `UniqueTraderCollector` for
  `get_trader_counts(pool_id)`. The collector keeps a current 15-second
  in-memory window and a rolling 24-hour structure, so the value is
  snapshot-time state: the collector's current count at persistence time. It
  can lag, lead or otherwise differ from the closed window
  `volume_windows_15s.window_start = grid_ts - 15s`. That is a different
  contract, not necessarily corrupt data.

## Source ordering hazard

The dense 15 s SQL should keep the semantics consistent:

- If `volume_windows_15s` is present, use it for closed-window swaps,
  volume, buy/sell volume and unique traders.
- If it is absent, mark fallback values from `pool_timeseries` as
  fallback/state-derived, not as equivalent closed-window aggregates.

The current SQL in `helios/database/dense_15s_frame.py` does this for swaps
and volume, but takes unique traders from `pool_timeseries` first:
`COALESCE(ptx.unique_traders_15s, v.unique_traders, 0)`.

The practical rule:

```text
Do not compare volume_windows_15s.swap_count to pool_timeseries.unique_traders_15s
as if they are guaranteed to describe the same 15-second interval.
```

## Retraining implications

### Canonical feature sources

For dense 15 s retraining, prefer these source contracts:

| Feature concept | Canonical source when available | Interpretation |
|---|---|---|
| `swap_count_15s` | `volume_windows_15s.swap_count` | Closed-window swap count |
| `volume_15s_usd` | `volume_windows_15s.volume_usd` | Closed-window priced USD volume |
| `buy_volume_15s_usd` | `volume_windows_15s.buy_volume_usd` | Closed-window buy-side USD volume |
| `sell_volume_15s_usd` | `volume_windows_15s.sell_volume_usd` | Closed-window sell-side USD volume |
| `unique_traders_15s` | `volume_windows_15s.unique_traders` | Closed-window distinct trader wallets |
| `liquidity_usd` | as-of `pool_timeseries.liquidity_usd` | Latest state at or before `grid_ts` |
| `price_state` | as-of `pool_timeseries.token1_price_vs_token2` | Latest state price at or before `grid_ts` |
| `unique_traders_24h` | as-of `pool_timeseries.unique_traders_24h` unless reconstructed separately | Rolling/as-of trader state, not a same-window field |

### Ratios and derived features

Derive same-window ratios only from same-window sources. Good examples:

```text
volume_windows_15s.unique_traders / NULLIF(volume_windows_15s.swap_count, 0)
volume_windows_15s.volume_usd / NULLIF(volume_windows_15s.swap_count, 0)
volume_windows_15s.buy_volume_usd / NULLIF(volume_windows_15s.volume_usd, 0)
```

Avoid:

```text
pool_timeseries.unique_traders_15s / volume_windows_15s.swap_count
```

That ratio can manufacture a false "many swaps from almost no traders"
signal.

### Distribution checks

Before retraining on 15-second activity features, run distribution checks
split by source:

- rows where `volume_window_present = true`
- rows where `unique_traders_15s_source = volume_windows_15s.unique_traders`
- rows where `unique_traders_15s_source = pool_timeseries.unique_traders_15s`
- rows where `swap_count_source = volume_windows_15s` and
  `unique_traders_15s_source = pool_timeseries.unique_traders_15s`

If the model uses `unique_traders_15s`, the training set should either use
`volume_windows_15s.unique_traders` consistently, or explicitly encode
source and missingness and accept that fallback rows have a different
contract. Do not silently mix these rows as if they were semantically
identical.

### Live/backfill parity

The retraining corpus and the serving frame should use the same dense-frame
query or the same shared feature builder. If historical backfill computes
closed-window trader counts from swap-level rows while live serving reads
current-state `pool_timeseries.unique_traders_15s`, the model learns one
contract and serves on another.

For model-readiness checks, compare `volume_windows_15s.swap_count`,
`volume_windows_15s.unique_traders`, dense-frame `swap_count_15s`,
dense-frame `unique_traders_15s` and the dense-frame quality flags. In the
healthy state, the closed-window dense activity fields all come from
`volume_windows_15s`.

### `unique_traders_24h`

`unique_traders_24h` is a rolling/as-of field, not a closed 15-second window
field. It can still serve as a momentum or crowd-size feature, but treat it
differently from `unique_traders_15s`:

- Keep it as an as-of feature when using current runtime surfaces.
- Do not use it as proof that a particular 15-second window had a given
  number of traders.
- If exact historical 24h distinctness matters for R&D, reconstruct it from
  swap/trader-level data where available and compare it with
  `pool_timeseries.unique_traders_24h`.

## Pitfalls

- A row can show plausible swaps and volume but a misleadingly low
  `pool_timeseries.unique_traders_15s` if the dense frame mixes sources. Do
  not diagnose this as a PumpSwap AMM quirk until you have checked
  `volume_windows_15s.unique_traders`.
- `pool_timeseries.volume_15s_usd` can match `volume_windows_15s.volume_usd`
  in some rows and not in others, because snapshot timing and window
  rotation interact. The volume calculator's window rotates only when a
  priced swap arrives, so the snapshots of an idle pool repeat its last
  window's volume until its next swap; `volume_windows_15s` has no row for
  those windows, and the dense frame reads `pool_timeseries` there.
- `swap_transactions` is the most raw reconstructable surface when
  populated, but persistence gates mean it may not exist for every live
  pool or window.
- Missing `unique_traders_windows` rows do not automatically mean
  `volume_windows_15s.unique_traders` is unusable; they are different
  persistence paths.

## Verdict

The underlying `volume_windows_15s` aggregate looks conceptually OK for
same-window 15 s modelling when populated. The confusing part is the
dense/read-path semantics: `volume_windows_15s.swap_count` shown beside
`pool_timeseries.unique_traders_15s` in a UI or ML frame can look like a
real market pattern when it is a source-mixing artifact. The classification:

- **Not a confirmed on-chain-data or closed-window aggregate bug.**
- **Not safe to treat the current mixed dense `15s traders` display as
  same-window truth.**
- **Best described as a read-model/feature-contract hazard until the dense
  frame consistently prefers `volume_windows_15s.unique_traders` when a
  volume window is present.**

For retraining, the safest posture is:

```text
Use volume_windows_15s consistently for closed 15s activity.
Use pool_timeseries for as-of state.
Keep quality/source flags visible in audits.
```

## References

- Dense frame SQL: `helios/database/dense_15s_frame.py`
- Snapshot enrichment: `helios/orchestrator/pipeline/stages/persistence_stage.py`
- Volume-window aggregation: `helios/calculators/volume_calculator.py`
- Unique-trader collector: `helios/collectors/unique_trader_collector.py`
- Related KB: @doc[10e6b76ed21644d2]
- Related KB: @doc[11fc4557732f4570]
- Related KB: @doc[2d548152c3f74999]
