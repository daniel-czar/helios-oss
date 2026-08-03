---
id: 9b796ccd690dcd5d
alias: "opinion slice crew spirit system purse"
kind: note
title: "DecisionLayer S1 Decision (historical)"
created: 2026-04-11
updated: 2026-08-03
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
    note: "Current XGB decision layer (this page is superseded by it)"
  - rel: see_also
    id: 13aa1777102012c6
    note: "Tracked buy-side decision doc"
  - rel: see_also
    id: ed074925614fcbf5
    note: "Tracked sell-side decision doc"
---

# So what

This document is preserved as the prior LGBM/conformal/`2x + 6h` decision layer.

For the current repo-declared XGB promotion truth, use
[XGB Decision Layer S1](../prediction_and_models/xgb_decision_layer_s1_7abbd949ee9c6089.md).

The remainder of this file is intentionally preserved as historical content. It should not be read as the present-tense repo-default contract.

# Canonical Decision Layer

- underlying fixed buy model:
  - clean trajectory-family no-FAISS `lgbm_buy_alt_v1`
- underlying buy-model operating point:
  - `0.52`
- promoted live entry rule:
  - conformal confident-buy `prediction_set == [1]`
- live eligibility gate:
  - `entry_liquidity_usd >= 5000`
- audited numeric equivalence on the closeout surface:
- equivalent to platt score `> 0.6834071401203037`
- the paired historical negative-class conformal cutoff was
  `0.3165928598796963`
- fixed sell rule:
  - rules-only `2x + 6h timeout`

# Why This Wins

- Calibration did not earn promotion:
  - the `platt` wrapper produced zero heldout flips at `0.52`
  - it worsened heldout Brier, log loss, and ECE
  - practical implication:
    - calibrated-only probability did not add a usable live decision signal
- Conformal did earn promotion:
  - the conformal confident-buy subset cut trade count from `311` to `169`
  - it improved robust buy-side basket quality
  - it also improved realized sell-side outcomes on the same heldout surface
- The comparison was anchored cleanly:
  - the raw `0.52` row exactly reproduced the published sell-side baseline surface
  - practical implication:
    - the promotion decision came from a fair same-surface comparison, not from drift in the underlying pair
- `problem_02` changed the live contract:
  - selected unlabeled low-liquidity rows were poisoning live-looking results
  - adding `entry_liquidity_usd >= 5000` removed that out-of-contract cohort
- `problem_01` changed the sell answer:
  - once the low-liquidity cohort was removed, the mixed `>= 2x / 4x` pair lost
  - the aligned `>= 2x / 2x + 6h` row won decisively
  - practical implication:
    - the live decision layer is now both gated and aligned

# Trusted Metrics For Later Strategy Work

Carry forward:

- selection count / selection rate
- buy-side `ge_2x`
- buy-side median `r_realizable`
- buy-side capped or outlier-controlled mean `r_realizable`
- gate-skip counts and low-liquidity confident-buy counts
- realized target-hit rate under `2x + 6h timeout`
- realized median exit multiple
- realized median hold
- realized `20x`-capped mean exit multiple

Do not carry forward uncapped raw means as primary ranking metrics.

# Relationship To The Tracked Buy / Sell Docs

- tracked buy-side doc:
  - records the underlying selected buy model and its operating threshold anchor
  - path:
    - `docs/knowledge/phase_3a3_buy_side_decision_13aa1777102012c6.md`
- tracked sell-side doc:
  - records the current operational sell rule and the historical displacement of the earlier `4x + 6h` pure sell-side winner
  - path:
    - `docs/knowledge/sell_side_decision_ed074925614fcbf5.md`
- this doc:
  - records the promoted *live* combined contract after the confidence-layer, liquidity-gating, and target-alignment decisions

# Immediate Next Use

`strategy_s1` should treat the fixed canonical policy pair as:

- entry:
  - conformal confident-buy `prediction_set == [1]`
  - fail-closed liquidity gate `entry_liquidity_usd >= 5000`
- sell:
  - rules-only `2x + 6h timeout`

Unless one side is explicitly reopened, later strategy and forward-eval work should use this exact pair.
