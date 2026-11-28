---
id: 13aa1777102012c6
alias: "beauty expose tape cake abuse glide"
kind: note
title: "Phase 3A3 Buy-Side Decision (historical)"
created: 2026-04-10
updated: 2026-11-28
domain: technical
subsystem: history_and_superseded_paths
doc_role: concept
canon_status: historical
doc_status: final
summary: "Superseded tracked record of the prior LGBM buy-side canon and `0.52` anchor, preserved as lineage after the XGB repo-promotion lane."
tags: [history, buy, lgbm, decision, superseded]
projects: [project_helios]
links:
  - rel: see_also
    id: 904945baa3c94be6
    note: "XGB buy-runtime decision, which superseded this page"
  - rel: see_also
    id: ed074925614fcbf5
    note: "Canonical tracked sell-side decision doc"
  - rel: see_also
    id: 9b796ccd690dcd5d
    note: "Canonical tracked decision-layer doc"
---

# Phase 3A3 buy-side decision (historical)

This page records the buy-model winner of the LGBM canon and its research
anchor `0.52`.
[XGB Buy Runtime Decision](../prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md)
superseded it; read this page for lineage, not as the repo-default contract.

## The selected policy

- **Branch:** clean trajectory-family, no FAISS, `lgbm_buy_alt_v1`.
- **Operating threshold:** `0.52`.
- **Rejected challenger:** a liquidity-only summary sidecar.

In the live contract, `0.52` stayed the underlying operating-threshold
anchor. Entry went through the conformal confident-buy rule
`prediction_set == [1]` and the fail-closed liquidity gate
`entry_liquidity_usd >= 5000`
([DecisionLayer S1 Decision](decision_layer_s1_9b796ccd690dcd5d.md)), and the
exit was rules-only `2x + 6h timeout`
([Sell-Side Decision](sell_side_decision_ed074925614fcbf5.md), which also
records how it displaced the earlier `4x + 6h` pure sell-side winner).

## Why `0.52` won

- The clean mainline control run exactly matched the prior `0.48` control, so
  the underlying branch was stable.
- The exact threshold matrix on that confirmed score surface showed `0.52` as
  the strongest strict operating point.
- Relative to the completed `0.48` row, `0.52` improved both held-out splits
  while trimming the basket only modestly.

| Split | Hit rate | Mean |
| :-- | :-- | :-- |
| test | `58.82% -> 60.80%` | `r_realizable 5.3391 -> 5.6407` |
| validation | `74.48% -> 75.19%` | `r_realizable 6.1195 -> 6.4964` |

## Rejected alternative: the liquidity-only sidecar

The sidecar was fairly retuned and still lost. Its best rescue point was also
`0.52`, it never beat the mainline on same-threshold validation mean
`r_realizable`, and its edge after density adjustment was modest rather than
decisive.

## Metrics

Model-level ranking metrics:

| Split | AP | ROC AUC | top-k precision |
| :-- | :-- | :-- | :-- |
| test | `0.6248` | `0.7305` | `0.7667` |
| validation | `0.7895` | `0.7812` | `0.8710` |

Decision-level metrics at `0.52`. The uplift rows join the confirmed buy-side
score surface back to the held-out `r_realizable` labels, on labeled pools
only, and compare the selected basket with the full labeled cohort.

| | test | validation |
| :-- | :-- | :-- |
| Selected pools | `161 / 332` (`48.49%`) | `150 / 333` (`45.05%`) |
| `ge_2x` rate, full labeled cohort | `42.27%` | `52.75%` |
| `ge_2x` hit rate, selected basket | `60.80%` | `75.19%` |
| `ge_2x` uplift, percentage points absolute / relative | `+18.53` / `+43.8%` | `+22.44` / `+42.5%` |
| Mean `r_realizable`, full labeled cohort | `3.8360` | `4.1538` |
| Raw mean `r_realizable`, selected basket | `5.6407` | `6.4964` |
| Mean `r_realizable` uplift, absolute / relative | `+1.8046` / `+47.0%` | `+2.3426` / `+56.4%` |
| Capped mean at `80`, selected basket | `5.4063` | `5.9850` |
| Median `r_realizable`, selected basket | `2.5647` | `2.9336` |

The filter cut the held-out universes to roughly half the names while
materially improving `ge_2x` hit probability and median realized upside.

## Realizability audit

The audit judged the result partly sensitive but still acceptable, and
buy-side selection remained closed.

What it confirmed:

- The canonical buy-side evaluation already used the realizability-aware,
  liquidity-gated `r_realizable_scam_v1` label surface.
- Scam filtering did not erase the edge. On `scam_flag == 0`, combined
  held-out `ge_2x` still improved from `48.15%` to `67.52%`, and the combined
  capped mean at `80` from `3.924` to `6.126`.
- Outlier control preserved the signal. Excluding `r_realizable > 80` left
  combined held-out `ge_2x` at `47.49% -> 67.86%`; the supplemental
  `liq_at_r_realizable >= 20000` panel gave `50.19% -> 68.64%`.

What it downgraded: uncapped raw mean `r_realizable` was too tail-sensitive
to serve as the primary decision metric. In the combined labeled held-out
selected basket, the top `2` winners explained `46.90%` of the raw
mean-uplift mass and the top `5` explained `85.77%`; removing the top `10`
flipped the remaining raw mean uplift negative.

Metrics trusted after the audit:

- selection count / selection rate
- `ge_2x` hit rate
- median `r_realizable`
- capped or outlier-controlled mean `r_realizable`

The result was research-surface buy-side selection alpha, not final live
trading alpha. It did not include live base-rate rebasing, sell-policy
effects, conformal gating, slippage and execution frictions, or
capital-allocation rules.
