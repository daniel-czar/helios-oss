---
id: ed074925614fcbf5
alias: "unfair demise enable secret witness whisper"
kind: note
title: "Sell-Side Decision (historical)"
created: 2026-04-11
updated: 2026-11-28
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
    note: "XGB sell-side posture, which superseded this page"
  - rel: see_also
    id: 13aa1777102012c6
    note: "Canonical tracked buy-side decision doc"
  - rel: see_also
    id: 9b796ccd690dcd5d
    note: "Canonical tracked decision-layer doc"
---

# Sell-side decision (historical)

This page records the sell rule of the LGBM canon, rules-only
`2x + 6h timeout`, which displaced the earlier `4x + 6h` pure sell-side
winner. [XGB Sell-Side Posture](../trading_and_execution/xgb_sell_side_posture_f2b5bb162072995b.md)
superseded it; read this page for lineage, not as the repo-default contract.

## The sell rule

| Setting | Value |
| :-- | :-- |
| Policy family | rules-only |
| Target | `2x` |
| Timeout | `6h` |

Canonical replay semantics:

- entry = first non-null dense-grid `multiple` row;
- target hit = first observed 15s close before expiry where `multiple >= 2x`;
- timeout exit = last observed non-null 15s window at or before `6h`.

It paired with the clean trajectory-family no-FAISS buy model
`lgbm_buy_alt_v1` at `0.52`
([Phase 3A3 Buy-Side Decision](phase_3a3_buy_side_decision_13aa1777102012c6.md))
and the live entry rule conformal confident-buy `prediction_set == [1]`
behind the fail-closed liquidity gate `entry_liquidity_usd >= 5000`
([DecisionLayer S1 Decision](decision_layer_s1_9b796ccd690dcd5d.md)).
Downstream decision-layer and strategy work were to treat this pair as fixed
input unless one side was explicitly reopened.

## Why `2x + 6h` won

A bounded alignment study compared three rows on the cleaned gated surface:

- predict `>= 2x`, exit `2x + 6h`;
- predict `>= 2x`, exit `4x + 6h`;
- predict `>= 4x`, exit `4x + 6h`.

The aligned `2x + 6h` row won. On the same `102` cleaned trades it improved:

| Metric | Change |
| :-- | :-- |
| Realized target-hit rate | `40.20% -> 78.43%` |
| Median hold | `152.0m -> 63.9m` |

The exit rule then matched what the entry rule was actually good at
selecting. Against the end of the original `3B` pack, simple rules still won,
the live target moved from `4x` to `2x`, and the `6h` timeout convention
survived.

## The earlier `4x + 6h` result

On the pure sell-side path, rules-only `4x + 6h timeout` beat `4x + 4h`,
`4x + 8h`, `4x + 12h` and FAISS-augmented current-exit challengers. That
result was real and remains useful historical evidence. It stopped being the
operational sell answer because later alignment work changed the full-system
answer.

## Rejected alternatives

- **Keeping `4x + 6h timeout` operationally.** After the liquidity gate
  closed `problem_02`, alignment work showed it asked a `>= 2x` entry selector
  to behave like a `>= 4x` harvester.
- **Faithful `>= 4x / 4x` operationalization.** Under the same conformal
  wrapper plus liquidity gate, it selected zero trades.
- **Reopening around a FAISS-augmented current-exit model.** FAISS stayed
  interesting diagnostically, and as a later modeling direction, but it never
  earned operational promotion on trusted payout metrics.

## Trusted metrics

- combined target-hit rate
- combined median exit multiple
- combined median hold
- combined `20x`-capped mean
- stronger-liquidity sensitivity panels when available

Uncapped raw mean was not trusted as a ranking metric: the sell-side raw
replay surface was too vulnerable to scam-like or non-realizable tail rows.
