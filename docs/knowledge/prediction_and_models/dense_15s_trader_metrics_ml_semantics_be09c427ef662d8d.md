---
id: be09c427ef662d8d
alias: "safe evolve antique tell glare shoot"
kind: kb
title: "Dense 15s Trader Metrics and ML Retraining Semantics"
created: 2026-05-01
updated: 2026-05-04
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
    heading: "5. ML/R&D And Retraining Implications"
---

# Knowledge Base - Dense 15s Trader Metrics and ML Retraining Semantics

## 0. Overview

**Summary:**  
For dense 15-second modelling, `volume_windows_15s.unique_traders` is the closest persisted same-window trader count for a closed swap window. `pool_timeseries.unique_traders_15s` is a snapshot-time live collector value and must not be casually interpreted as the unique-trader count for the same closed window as `volume_windows_15s.swap_count`.

**Scope:**  
This KB covers RPC-live and dense 15s feature interpretation for PumpSwap/RPC-native modelling. It is especially relevant before retraining or evaluating models that use `swap_count_15s`, `volume_15s_usd`, `unique_traders_15s`, or ratios derived from those fields.

**Non-goals:**  
- Replacing the full dense-frame design doc.
- Certifying all historical/backfill rows.
- Defining the final promoted model feature set.

---

## 1. Definitions & Terminology

- Closed 15s window - A wall-clock 15-second interval such as `[12:27:45, 12:28:00)`.
- `grid_ts` - The timestamp at the right edge of the dense frame row. For `[12:27:45, 12:28:00)`, `grid_ts = 12:28:00`.
- `volume_windows_15s` - Sparse, swap-active 15-second aggregate table keyed by `(pool_id, window_start)`.
- `volume_windows_15s.unique_traders` - Distinct trader wallets observed among parsed swaps in that closed 15-second window.
- `pool_timeseries` - State snapshot table. Rows are persisted when the live pipeline snapshots pool state.
- `pool_timeseries.unique_traders_15s` - The live unique-trader collector's current 15-second count at snapshot persistence time, not guaranteed to be the same closed window as a dense row's `volume_windows_15s` metrics.
- Same-window feature - A feature whose numerator and denominator refer to the same closed window, for example `volume_windows_15s.unique_traders / volume_windows_15s.swap_count`.
- As-of state feature - A feature read from the latest state snapshot at or before `grid_ts`, for example liquidity, state price, or a rolling 24h trader approximation.

---

## 2. Background & Context

Helios has two persisted surfaces that can contain 15-second-looking activity fields:

- `volume_windows_15s` stores closed swap-window aggregates: swaps, unique traders, volume, buy volume, sell volume, and closing price.
- `pool_timeseries` stores pool state snapshots enriched by side collectors at persistence time.

The dense 15s frame intentionally combines these surfaces:

- `pool_timeseries` is the right surface for as-of pool state such as liquidity and state price.
- `volume_windows_15s` is the right surface for closed 15-second swap-window activity.

The confusion arises when a dense row uses `volume_windows_15s.swap_count` for swaps but `pool_timeseries.unique_traders_15s` for traders. Those values can describe different live windows.

---

## 3. Core Concepts & Model

For a closed window such as:

```text
[12:27:45, 12:28:00)
```

the canonical same-window aggregate fields are:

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

The dense row at `grid_ts = 12:28:00` should treat that row as the closed-window activity source.

`pool_timeseries` should be thought of differently:

```sql
SELECT *
FROM pool_timeseries
WHERE pool_address = :pool_id
  AND timestamp <= '2026-05-01 12:28:00+00'
ORDER BY timestamp DESC
LIMIT 1;
```

That row is an as-of state snapshot. It can be useful for liquidity, state price, lifecycle stage, and rolling state-like fields. It should not override a present `volume_windows_15s.unique_traders` value when the ML feature means "unique traders in the closed 15s swap window."

---

## 4. How It Works (Mechanics)

### 4.1 `volume_windows_15s.unique_traders`

`VolumeCalculator` aggregates parsed swap transactions into 15-second windows. Within the current volume window it increments `swap_count`, volume fields, buy/sell splits, and an internal set of `trader_wallet` values. The persisted `unique_traders` value is the size of that set for the closed window.

This is the closest persisted table/field to on-chain swap activity for same-window 15-second modelling, because it is tied to the same row as `swap_count` and USD volume.

### 4.2 `pool_timeseries.unique_traders_15s`

`PersistenceStage` enriches each pool state snapshot by asking the live `UniqueTraderCollector` for `get_trader_counts(pool_id)`. That collector maintains a current 15-second in-memory window and a rolling 24-hour structure.

This means `pool_timeseries.unique_traders_15s` is snapshot-time state. It can lag, lead, or otherwise differ from the closed window represented by `volume_windows_15s.window_start = grid_ts - 15s`.

This is not necessarily corrupt data. It is a different contract.

### 4.3 Dense 15s Source Ordering Hazard

The dense 15s SQL should preserve semantic consistency:

- If `volume_windows_15s` is present, use it for closed-window swaps, volume, buy/sell volume, and unique traders.
- If `volume_windows_15s` is absent, fallback values from `pool_timeseries` must be marked as fallback/state-derived, not as equivalent closed-window aggregates.

The practical rule:

```text
Do not compare volume_windows_15s.swap_count to pool_timeseries.unique_traders_15s
as if they are guaranteed to describe the same 15-second interval.
```

---

## 5. ML/R&D And Retraining Implications

### 5.1 Canonical Feature Source For Retraining

For dense 15s retraining, prefer these source contracts:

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

### 5.2 Ratios And Derived Features

Only derive same-window ratios from same-window sources. Good examples:

```text
volume_windows_15s.unique_traders / NULLIF(volume_windows_15s.swap_count, 0)
volume_windows_15s.volume_usd / NULLIF(volume_windows_15s.swap_count, 0)
volume_windows_15s.buy_volume_usd / NULLIF(volume_windows_15s.volume_usd, 0)
```

Avoid:

```text
pool_timeseries.unique_traders_15s / volume_windows_15s.swap_count
```

That ratio can manufacture a false "many swaps from almost no traders" signal.

### 5.3 Distribution Checks Before Retraining

Before retraining on 15-second activity features, run distribution checks that split by source:

- rows where `volume_window_present = true`
- rows where `unique_traders_15s_source = volume_windows_15s.unique_traders`
- rows where `unique_traders_15s_source = pool_timeseries.unique_traders_15s`
- rows where `swap_count_source != unique_traders_15s_source`

If the model uses `unique_traders_15s`, the training set should either:

- use `volume_windows_15s.unique_traders` consistently, or
- explicitly encode source/missingness and accept that fallback rows have a different contract.

Do not silently mix these rows as if they are semantically identical.

### 5.4 Live/Backfill Parity

The retraining corpus and serving frame should use the same dense-frame query or the same shared feature builder. If historical backfill computes closed-window trader counts from swap-level rows and live serving reads current-state `pool_timeseries.unique_traders_15s`, the model will learn one contract and serve on another.

For model-readiness checks, compare:

- `volume_windows_15s.swap_count`
- `volume_windows_15s.unique_traders`
- dense-frame `swap_count_15s`
- dense-frame `unique_traders_15s`
- dense-frame quality flags

The expected healthy state is that closed-window dense activity fields come from `volume_windows_15s` together.

### 5.5 `unique_traders_24h`

`unique_traders_24h` is a rolling/as-of field, not a closed 15-second window field. It may still be useful as a momentum or crowd-size feature, but it should be treated differently from `unique_traders_15s`.

Recommendations:

- Keep `unique_traders_24h` as an as-of feature if using current runtime surfaces.
- Do not use it as proof that a particular 15-second window had a given number of traders.
- If exact historical 24h distinctness matters for R&D, reconstruct it from swap/trader-level data where available and compare against `pool_timeseries.unique_traders_24h`.

---

## 6. Pitfalls & Gotchas

- A row can show plausible swaps and volume but a misleadingly low `pool_timeseries.unique_traders_15s` if the dense frame mixes sources.
- This should not be diagnosed as a PumpSwap AMM quirk until `volume_windows_15s.unique_traders` has been checked.
- It is possible for `pool_timeseries.volume_15s_usd` to match `volume_windows_15s.volume_usd` in some rows and not in others, because snapshot timing and window rotation interact.
- `swap_transactions` is the most raw reconstructable surface when populated, but it may not be available for every live pool/window depending on persistence gates.
- Missing `unique_traders_windows` rows do not automatically mean `volume_windows_15s.unique_traders` is unusable; they are different persistence paths.

---

## 7. Verdict: OK, Bug, Or Confusing?

The underlying `volume_windows_15s` aggregate looks conceptually OK for same-window 15s modelling when populated.

The confusing part is the dense/read-path semantics: if a UI or ML frame displays `volume_windows_15s.swap_count` beside `pool_timeseries.unique_traders_15s`, it can look like a real market pattern when it is actually a source-mixing artifact.

So the classification is:

- **Not a confirmed on-chain-data or closed-window aggregate bug.**
- **Not safe to treat the current mixed dense `15s traders` display as same-window truth.**
- **Best described as a read-model/feature-contract hazard until the dense frame consistently prefers `volume_windows_15s.unique_traders` when a volume window is present.**

For retraining, the safest posture is:

```text
Use volume_windows_15s consistently for closed 15s activity.
Use pool_timeseries for as-of state.
Keep quality/source flags visible in audits.
```

---

## 8. References

- Dense frame SQL: `helios/database/dense_15s_frame.py`
- Snapshot enrichment: `helios/orchestrator/pipeline/stages/persistence_stage.py`
- Volume-window aggregation: `helios/calculators/volume_calculator.py`
- Unique-trader collector: `helios/collectors/unique_trader_collector.py`
- Related KB: @doc[10e6b76ed21644d2]
- Related KB: @doc[11fc4557732f4570]
- Related KB: @doc[2d548152c3f74999]
