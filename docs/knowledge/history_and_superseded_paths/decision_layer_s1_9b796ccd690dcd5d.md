---
id: 9b796ccd690dcd5d
alias: "opinion slice crew spirit system purse"
kind: note
title: "DecisionLayer S1 Decision (historical)"
created: 2026-04-11
updated: 2026-11-28
domain: technical
subsystem: history_and_superseded_paths
doc_role: concept
canon_status: historical
doc_status: final
summary: "Superseded tracked record of the prior LGBM/conformal/`2x` decision layer, preserved as lineage after the XGB repo-promotion lane."
tags: [history, decision, lgbm, conformal, superseded]
projects: [project_helios]
links:
  - rel: see_also
    id: 7abbd949ee9c6089
    note: "XGB decision layer, which superseded this page"
  - rel: see_also
    id: 13aa1777102012c6
    note: "Tracked buy-side decision doc"
  - rel: see_also
    id: ed074925614fcbf5
    note: "Tracked sell-side decision doc"
---

# DecisionLayer S1 decision (historical)

This page records the combined decision layer of the LGBM canon: a fixed
LGBM buy model, a conformal entry rule, a liquidity gate and a rules-only
`2x + 6h` exit. It was the record of the live contract after the
confidence-layer, liquidity-gating and target-alignment decisions.
[XGB Decision Layer S1](../prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md)
superseded it; read this page for lineage, not as the repo-default contract.

## The decision layer

| Part | Rule |
| :-- | :-- |
| Fixed buy model | clean trajectory-family no-FAISS `lgbm_buy_alt_v1` |
| Buy-model operating point | `0.52` |
| Live entry rule | conformal confident-buy `prediction_set == [1]` |
| Live eligibility gate | fail-closed `entry_liquidity_usd >= 5000` |
| Sell rule | rules-only `2x + 6h timeout` |

An audit on the closeout surface found the entry rule numerically equivalent
to a platt score `> 0.6834071401203037`. The paired historical
negative-class conformal cutoff was `0.3165928598796963`.

Later strategy work (`strategy_s1`) and forward evaluation were to use this
exact pair as fixed input unless one side was explicitly reopened.

## Why it won

- **Conformal earned promotion.** The conformal confident-buy subset cut the
  trade count from `311` to `169`, improved robust buy-side basket quality,
  and improved realized sell-side outcomes on the same heldout surface.
- **The comparison was fair.** The raw `0.52` row exactly reproduced the
  published sell-side baseline surface, so the promotion came from a
  same-surface comparison, not from drift in the underlying pair.
- **`problem_02` added the gate.** Selected unlabeled low-liquidity rows were
  poisoning live-looking results. `entry_liquidity_usd >= 5000` removed that
  out-of-contract cohort.
- **`problem_01` changed the sell answer.** With the low-liquidity cohort
  removed, the aligned `>= 2x / 2x + 6h` row won decisively, so the layer was
  both gated and aligned.

## Rejected alternatives

- **Calibration alone.** The `platt` wrapper produced zero heldout flips at
  `0.52` and worsened heldout Brier, log loss and ECE. A calibrated-only
  probability added no usable live decision signal.
- **The mixed `>= 2x / 4x` pair.** It lost once the low-liquidity cohort was
  removed (`problem_01`).

## Trusted metrics

The page set these metrics to carry forward:

- selection count / selection rate
- buy-side `ge_2x`
- buy-side median `r_realizable`
- buy-side capped or outlier-controlled mean `r_realizable`
- gate-skip counts and low-liquidity confident-buy counts
- realized target-hit rate under `2x + 6h timeout`
- realized median exit multiple
- realized median hold
- realized `20x`-capped mean exit multiple

Uncapped raw means were not to be used as primary ranking metrics.

## Related pages

- [Phase 3A3 Buy-Side Decision](phase_3a3_buy_side_decision_13aa1777102012c6.md):
  the selected buy model and its operating-threshold anchor.
- [Sell-Side Decision](sell_side_decision_ed074925614fcbf5.md): the sell rule
  and the displacement of the earlier `4x + 6h` pure sell-side winner.
