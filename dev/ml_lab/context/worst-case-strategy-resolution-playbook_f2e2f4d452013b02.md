---
id: f2e2f4d452013b02
alias: "very bless crush piano beauty library"
kind: note
title: "ML Lab Worst-Case Strategy Resolution Playbook"
created: 2026-05-03
updated: 2026-05-03
status: draft
summary: "Fallback approaches for turning a promising but not-yet-tradeable ML signal into an actionable policy."
---

# Worst-Case Strategy Resolution Playbook

## So What

If the current Fresh PumpSwap clean-organic workflow still fails to produce a
positive tradeable policy, that does not automatically mean the alpha is dead.
It means the current combination of target, policy shape, feature timing, and
economics has not crossed the actionability line yet.

The calm posture is to treat the remaining work as a set of resolution paths:
better ranking, smaller cleaner universe, better uncertainty handling, more
specific labels, later prediction time, or better loss-side economics.

## Trigger

Use this playbook when:

- a promising model family has real signal but poor conservative PnL;
- a cascade/funnel leaves too many false positives;
- direct rankers fail to clear the break-even precision line;
- threshold sweeps become repetitive rather than explanatory;
- the team needs next moves that are not just "try another model."

## Candidate Resolution Paths

### 1. Constrained Blended Ensemble

Test a softer funnel without allowing naive score compensation.

Example shape:

```text
eligible only if hard vetoes pass
rank survivors by min / geometric / harmonic blend
```

This keeps manipulation, OOD, or viability weakness from being fully offset by
high pump-potential.

### 2. Heuristic Prefilter Plus Smaller-World Models

Use simple rules to shrink the denominator first, then train models only inside
the cleaner universe.

Example shape:

```text
remove obvious dead or junk pools
remove obvious manipulation or OOD pools
train clean-organic-vs-rest inside the remaining universe
```

This can work better than asking one model to learn the full denominator and
the final trade decision at the same time.

### 3. Budgeted Top-K Policy

Stop treating probability thresholds as the only policy form.

Ask:

```text
What are the best 5, 10, 20, or 50 candidates per day?
```

This can be more robust when market base rates drift and absolute model
probabilities are unstable.

### 4. Abstention / Confidence Bands

Trade only when the model is far from its decision boundary. Route the middle
to no-trade, review, or watch.

This is useful when a small high-confidence slice is strong but precision falls
apart as volume expands.

### 5. Dedicated False-Positive Labeling

If the blocker is "organic-looking losers," create more specific labels for
that enemy.

Possible phenotypes:

```text
organic_looking_failed_pump
fake_participation
early_pump_no_followthrough
liquidity_or_holder_trap
```

The goal is to stop training against a giant generic negative class when the
practical failure mode is much narrower.

### 6. Prediction-Time Tradeoff

Test whether later prediction cutoffs improve precision enough to justify lost
entry upside.

Examples:

```text
T+3min
T+4min
T+5min
```

The question is whether a slightly later signal separates clean organic winners
from organic-looking failures more reliably than T+2.

### 7. Exit / Loss-Side Policy

The conservative toy model treats every non-organic trade as a full loss. That
is useful as a hard stress test, but it may be harsher than a real execution
policy.

Potential loss-side levers:

- timeout exits;
- partial stop-losses;
- early follow-through checks;
- smaller initial sizing with scale-in only after confirmation.

This does not fix model precision, but it can change the economics enough to
make a marginal ranking surface actionably positive.

### 8. Solver-First Policy Search

Use the policy-search optimizer as the front door for threshold, band, gate,
and top-k selection.

The goal is to replace emotional hand tuning with:

```text
declared score surface
declared objective
declared constraints
mechanical frontier search
candidate policy cards
```

This makes no-go outcomes sharper and positive outcomes easier to validate.

## Preferred Order After A No-Go

If direct clean-organic rankers and the current cascade both fail, start with:

1. Constrained blend / soft funnel.
2. Budgeted top-k policy.
3. Heuristic prefilter plus smaller-world model.
4. False-positive phenotype labeling.
5. T+3/T+4 timing tradeoff.
6. Exit-policy economics.

This order prefers fast information gain before heavier label or execution
work.

## Interpretation Guardrails

- Do not treat manipulated winners as clean positives.
- Do not let pump-potential fully compensate for manipulation, OOD, or viability
  risk.
- Do not promote tiny one-off top-k curiosities as policies.
- Do not treat a failed threshold sweep as proof that the underlying signal is
  gone.
- Do not optimize old Pull A-D rows without fresh-day or fold-safe validation
  before promotion.
