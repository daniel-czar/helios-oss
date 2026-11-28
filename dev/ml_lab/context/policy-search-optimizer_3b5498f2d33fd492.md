---
id: 3b5498f2d33fd492
alias: "deputy pill device please wool empower"
kind: note
title: "ML Lab Policy Search Optimizer"
created: 2026-05-02
updated: 2026-11-28
status: draft
summary: "Outline for a future ML Lab module that searches gated policy spaces under explicit PnL and safety constraints."
---

# Policy search optimizer

This page is a design proposal. No policy-search module exists in
`dev/ml_lab/` yet.

This draft outlines a future ML Lab module: a reusable policy-search runner
that turns honest score surfaces into candidate policy frontiers. Once a
strategy is framed as a gated funnel rather than a blended score, policy
selection becomes a constrained search problem. The human job is to define
utility and safety constraints. The runner's job is to search thresholds,
review bands, top-k caps, and gate combinations without undocumented
interactive iteration or one-off scripts.

## Policy shape

A deployable policy is represented as:

```text
score registry
  -> gate definitions
  -> constrained policy search
  -> Pareto frontier
  -> candidate policy cards
  -> holdout / fresh-day / live-observation validation
```

In a funnel policy, each candidate decision is one of:

```text
eligible = pass all required gates
review = pass hard gates but hit ambiguity bands
reject = fail one or more hard gates
watch = missing required score/provenance or outside policy scope
```

## Search surface

The module should support mechanical search over:

- gate thresholds;
- review / abstain bands;
- top-k caps;
- required versus optional gates;
- score transforms and monotonic penalties;
- bucket-aware or class-aware utility formulas;
- candidate styles such as trade-friendly, balanced, and conservative.

For Fresh PumpSwap-style work, examples include:

- viability reject score thresholds;
- pump-potential thresholds;
- clean-organic quality thresholds;
- manipulation-risk veto thresholds;
- OOD / manifold-confidence review bands;
- clean-organic ranker thresholds;
- max daily or segment concentration.

## Objective and constraints

The optimizer should separate the objective from the constraints. Example
objective:

```text
maximize conservative_pnl
```

Example constraints:

```text
organic_eligible >= 35
organic_precision >= break_even_precision
manipulated_eligible <= cap
score_coverage == complete
max_day_concentration <= cap
```

The output should be a frontier, not one magic threshold:

- highest PnL;
- highest precision above minimum volume;
- most trade-friendly positive policy;
- most conservative positive policy;
- best diagnostic near-miss when no policy qualifies.

## Safety contract

The optimizer is only useful if the score surface is honest. Required
provenance:

- Every score has a model/artifact id and feature cutoff contract.
- OOF scores are used whenever tuning on rows that participated in model
  training.
- Held-out or chronological splits are explicit.
- Full-denominator score coverage is reported before policy results.
- Missing scores fail closed into `watch`, not implicit reject or eligible.
- Label-derived, post-entry, target-derived, and post-cutoff columns are
  banned.

The optimizer must make overfitting visible. A good-looking in-sample frontier
is not a promotion artifact unless it survives the required validation split.

## Reporting contract

Each candidate policy card should report:

- eligible, review, reject, and watch counts;
- positive/negative bucket composition;
- manipulated exposure separately;
- precision, recall where meaningful, and conservative PnL;
- payout sensitivity, such as 3.0x / 3.5x / 4.0x;
- top-k and threshold frontier rows;
- day and segment concentration;
- reason-code waterfall;
- highest-scoring false positives and false negatives;
- provenance and leakage checks.

## Why this belongs in ML Lab

The policy-search layer is reusable across experiments; it should not stay a
Fresh PumpSwap-only script. It belongs after model scoring and before
promotion:

```text
models / sidecars
  -> fold-safe score registry
  -> policy search optimizer
  -> candidate policy cards
  -> live-observation or deployment trial
```

This turns "which thresholds should we use?" into a reproducible artifact. It
also sharpens a no-go result: if no policy exists under the declared scores,
constraints, and validation split, the missing piece is model signal, feature
signal, labels, or economics rather than hand tuning.
