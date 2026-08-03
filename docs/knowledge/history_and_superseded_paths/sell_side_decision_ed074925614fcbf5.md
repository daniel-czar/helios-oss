---
id: ed074925614fcbf5
alias: "unfair demise enable secret witness whisper"
kind: note
title: "Sell-Side Decision (historical)"
created: 2026-04-11
updated: 2026-05-04
domain: technical
subsystem: history_and_superseded_paths
doc_role: concept
canon_status: historical
doc_status: final
summary: "Superseded tracked record of the prior sell-side canon, preserved as lineage after the XGB repo-promotion lane restored faithful `4x + 6h` defaults."
tags: [history, sell, exit, decision, superseded]
projects: [project_helios]
links:
  - rel: see_also
    id: f2b5bb162072995b
    note: "Current XGB sell-side posture (this page is superseded by it)"
  - rel: see_also
    id: 13aa1777102012c6
    note: "Canonical tracked buy-side decision doc"
  - rel: see_also
    id: 9b796ccd690dcd5d
    note: "Canonical tracked decision-layer doc"
---

# So what

This document is preserved as the prior sell-side canon.

For the current repo-declared XGB promotion truth, use
[XGB Sell-Side Posture](../trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md).

The remainder of this file is intentionally preserved as historical content. It should not be read as the present-tense repo-default contract.

# Role In The Canonical Stack

Read the tracked strategy docs like this:

- tracked buy-side doc:
  - records the underlying buy-model winner and threshold anchor `0.52`
- this doc:
  - records the current operational exit rule
  - preserves the historical note that `4x + 6h` was the earlier pure sell-side winner
- tracked decision-layer doc:
  - records the full current live contract:
    - `prediction_set == [1]`
    - `entry_liquidity_usd >= 5000`
    - `2x + 6h timeout`

# Current Operational Sell Rule

- policy family:
  - rules-only
- target:
  - `2x`
- timeout:
  - `6h`
- canonical replay semantics:
  - entry = first non-null dense-grid `multiple` row
  - target hit = first observed 15s close before expiry where `multiple >= 2x`
  - timeout exit = last observed non-null 15s window at or before `6h`

# Why This Wins Now

- the bounded alignment study compared:
  - predict `>= 2x`, exit `2x + 6h`
  - predict `>= 2x`, exit `4x + 6h`
  - predict `>= 4x`, exit `4x + 6h`
- the aligned `2x + 6h` row won on the cleaned gated surface
- on the same `102` cleaned trades, it improved:
  - realized target-hit rate:
    - `40.20% -> 78.43%`
  - median hold:
    - `152.0m -> 63.9m`
- practical implication:
  - this exit rule now matches what the entry rule is actually good at selecting

# Historical Sell-Side Lineage

The earlier pure sell-side path still matters:

- rules-only `4x + 6h timeout` beat:
  - `4x + 4h`
  - `4x + 8h`
  - `4x + 12h`
  - FAISS-augmented current-exit challengers
- that result was real and remains useful historical evidence
- it is no longer the current operational sell answer because later alignment work changed the full-system answer

# Trusted Metrics

Trust:

- combined target-hit rate
- combined median exit multiple
- combined median hold
- combined `20x`-capped mean
- stronger-liquidity sensitivity panels when available

Do not trust uncapped raw mean as a ranking metric. The sell-side raw replay surface is too vulnerable to scam-like or non-realizable tail rows.

# Rejected Alternatives

- reject operationally keeping `4x + 6h timeout`:
  - it was the earlier pure sell-side winner
  - but after the liquidity gate closed `problem_02`, alignment work showed it was asking a `>= 2x` entry selector to behave like a `>= 4x` harvester
- reject faithful `>= 4x / 4x` operationalization:
  - under the same conformal wrapper plus liquidity gate it selected zero trades
- reject reopening around a FAISS-augmented current-exit model:
  - FAISS remained interesting diagnostically, but it never earned operational promotion on trusted payout metrics

# Practical Interpretation

The sell-side answer is now cleaner than it was at the end of the original `3B` pack:

- simple rules still win
- the live operational target is now `2x`, not `4x`
- the `6h` timeout convention still survives
- FAISS remains interesting as a later modeling direction, but not as the current production candidate

# Current Downstream Fixed Pair

- buy-side counterpart:
  - clean trajectory-family no-FAISS `lgbm_buy_alt_v1` at `0.52`
  - tracked canonical doc:
    - `docs/knowledge/phase_3a3_buy_side_decision_13aa1777102012c6.md`
- promoted live entry rule:
  - conformal confident-buy `prediction_set == [1]`
  - fail-closed liquidity gate `entry_liquidity_usd >= 5000`
  - tracked canonical doc:
    - `docs/knowledge/decision_layer_s1_9b796ccd690dcd5d.md`
- sell-side decision:
  - rules-only `2x + 6h timeout`

Downstream decision-layer and strategy work should now treat this pair as fixed input unless one side is explicitly reopened.
