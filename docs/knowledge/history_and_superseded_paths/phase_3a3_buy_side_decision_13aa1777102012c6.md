---
id: 13aa1777102012c6
alias: "beauty expose tape cake abuse glide"
kind: note
title: "Phase 3A3 Buy-Side Decision (historical)"
created: 2026-04-10
updated: 2026-05-04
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
    note: "Current XGB buy-runtime decision (this page is superseded by it)"
  - rel: see_also
    id: ed074925614fcbf5
    note: "Canonical tracked sell-side decision doc"
  - rel: see_also
    id: 9b796ccd690dcd5d
    note: "Canonical tracked decision-layer doc"
---

# So what

This document is preserved as the prior LGBM buy-side canon.

For the current repo-declared XGB promotion truth, use
[XGB Buy Runtime Decision](../prediction_and_models/xgb_buy_runtime_decision_904945baa3c94be6.md).

The remainder of this file is intentionally preserved as historical content. It should not be read as the present-tense repo-default contract.

# Role In The Canonical Stack

Read the tracked strategy docs like this:

- this doc:
  - records the underlying buy-model winner
  - preserves the research anchor `0.52`
- tracked sell-side doc:
  - records the current operational exit rule and the historical displacement of the earlier `4x + 6h` pure sell-side winner
- tracked decision-layer doc:
  - records the full current live contract:
    - `prediction_set == [1]`
    - `entry_liquidity_usd >= 5000`
    - `2x + 6h timeout`

# Selected Buy-Side Policy

- branch:
  - clean trajectory-family
  - no FAISS
  - `lgbm_buy_alt_v1`
- operating threshold:
  - `0.52`
- rejected challenger:
  - liquidity-only summary sidecar

# Why This Wins

- The clean mainline control run exactly matched the prior `0.48` control, so
  the underlying branch is stable.
- The exact threshold matrix on that confirmed score surface showed `0.52` as the strongest strict operating point.
- Relative to the completed `0.48` row, `0.52` improved both held-out splits while only trimming the basket modestly:
  - test:
    - hit rate `58.82% -> 60.80%`
    - mean `r_realizable 5.3391 -> 5.6407`
  - validation:
    - hit rate `74.48% -> 75.19%`
    - mean `r_realizable 6.1195 -> 6.4964`
- The liquidity-only sidecar was fairly retuned and still lost:
  - its best rescue point was also `0.52`
  - it never beat the mainline on same-threshold validation mean `r_realizable`
  - its edge after density adjustment was modest rather than decisive

# Practical Metrics

## Model-Level Ranking Metrics

- test:
  - `AP 0.6248`
  - `ROC AUC 0.7305`
  - `top-k precision 0.7667`
- validation:
  - `AP 0.7895`
  - `ROC AUC 0.7812`
  - `top-k precision 0.8710`

## Decision-Level Metrics At `0.52`

- test:
  - selected `161 / 332` pools (`48.49%`)
  - selected-basket `ge_2x` hit rate: `60.80%`
  - selected-basket median `r_realizable`: `2.5647`
  - selected-basket raw mean `r_realizable`: `5.6407`
  - selected-basket capped mean at `80`: `5.4063`
- validation:
  - selected `150 / 333` pools (`45.05%`)
  - selected-basket `ge_2x` hit rate: `75.19%`
  - selected-basket median `r_realizable`: `2.9336`
  - selected-basket raw mean `r_realizable`: `6.4964`
  - selected-basket capped mean at `80`: `5.9850`

# Appendix: Canonical Buy-Side Alpha Snapshot

These are the decision-level uplift numbers for the chosen `0.52` operating point, computed by joining the confirmed buy-side score surface back to the held-out `r_realizable` labels on labeled pools only.

## Test Split Uplift

- full labeled cohort baseline:
  - mean `r_realizable`: `3.8360`
  - `ge_2x` rate: `42.27%`
- selected basket at `0.52`:
  - mean `r_realizable`: `5.6407`
  - `ge_2x` rate: `60.80%`
- uplift:
  - mean `r_realizable`: `+1.8046` absolute, `+47.0%` relative
  - `ge_2x` hit rate: `+18.53` percentage points absolute, `+43.8%` relative

## Validation Split Uplift

- full labeled cohort baseline:
  - mean `r_realizable`: `4.1538`
  - `ge_2x` rate: `52.75%`
- selected basket at `0.52`:
  - mean `r_realizable`: `6.4964`
  - `ge_2x` rate: `75.19%`
- uplift:
  - mean `r_realizable`: `+2.3426` absolute, `+56.4%` relative
  - `ge_2x` hit rate: `+22.44` percentage points absolute, `+42.5%` relative

# Interpretation

This is still a strong buy-side filter on the current research surface. It cuts the held-out universes down to roughly half the names while materially improving `ge_2x` hit probability and median realized upside.

The important post-audit refinement is that the uncapped raw mean should no longer be treated as the primary buy-side headline metric. The buy-side edge survives scam filtering, outlier control, and stricter liquidity sanity panels, but the raw mean uplift is materially concentrated in a small number of extreme winners.

# Audit Update: Realizability Sanity Check

Audit result:
- judgment:
  - partly sensitive but still acceptable
- practical implication:
  - buy-side selection remains closed

What the audit proved:
- the canonical buy-side evaluation was already using the realizability-aware, liquidity-gated `r_realizable_scam_v1` label surface
- scam filtering did not erase the edge:
  - on `scam_flag == 0`, combined held-out `ge_2x` still improved from `48.15%` to `67.52%`
  - on `scam_flag == 0`, combined capped mean at `80` still improved from `3.924` to `6.126`
- outlier control also preserved the signal:
  - excluding `r_realizable > 80` left combined held-out `ge_2x` at `47.49% -> 67.86%`
  - the supplemental `liq_at_r_realizable >= 20000` panel still gave `50.19% -> 68.64%`

What the audit downgraded:
- uncapped raw mean `r_realizable` is too tail-sensitive to use as the primary decision metric
- in the combined labeled held-out selected basket:
  - top `2` winners explained `46.90%` of raw mean-uplift mass
  - top `5` explained `85.77%`
  - removing top `10` flipped remaining raw mean uplift negative

What to trust going forward:
- selection count / selection rate
- `ge_2x` hit rate
- median `r_realizable`
- capped or outlier-controlled mean `r_realizable`

The honest caveat is that this is still research-surface buy-side selection alpha, not final live trading alpha. It does not yet include:
- live base-rate rebasing
- sell-policy effects
- conformal gating
- slippage and execution frictions
- capital-allocation rules

# Immediate Next Use

Current downstream fixed pair:
- buy side:
  - clean trajectory-family no-FAISS `lgbm_buy_alt_v1`
  - underlying operating threshold anchor `0.52`
- promoted live entry rule:
  - conformal confident-buy `prediction_set == [1]`
  - fail-closed liquidity gate `entry_liquidity_usd >= 5000`
- sell side:
  - rules-only `2x + 6h timeout`
- tracked sell-side counterpart:
  - `docs/knowledge/sell_side_decision_ed074925614fcbf5.md`
- tracked decision-layer counterpart:
  - `docs/knowledge/decision_layer_s1_9b796ccd690dcd5d.md`
