---
id: f2e2f4d452013b02
alias: "very bless crush piano beauty library"
kind: note
title: "ML Lab Worst-Case Strategy Resolution Playbook"
created: 2026-05-03
updated: 2026-11-28
status: draft
summary: "Fallback approaches for turning a promising but not-yet-tradeable ML signal into an actionable policy."
---

# Worst-case strategy resolution playbook

If the current Fresh PumpSwap clean-organic workflow still fails to produce a
positive tradeable policy, that does not automatically mean the alpha is
dead. It means the current combination of target, policy shape, feature
timing, and economics has not crossed the actionability line yet. This
playbook lists the resolution paths to try next.

## When to use it

- A promising model family has real signal but poor conservative PnL.
- A cascade/funnel leaves too many false positives.
- Direct rankers fail to clear the break-even precision line.
- Threshold sweeps become repetitive rather than explanatory.
- The team needs next moves that are not just "try another model."

## Resolution paths

### Constrained blended ensemble

Test a softer funnel without allowing naive score compensation:

```text
eligible only if hard vetoes pass
rank survivors by min / geometric / harmonic blend
```

This keeps manipulation, OOD, or viability weakness from being fully offset
by high pump-potential.

### Heuristic prefilter plus smaller-world models

Use simple rules to shrink the denominator first, then train models only
inside the cleaner universe:

```text
remove obvious dead or junk pools
remove obvious manipulation or OOD pools
train clean-organic-vs-rest inside the remaining universe
```

This can work better than asking one model to learn the full denominator and
the final trade decision at the same time.

### Budgeted top-k policy

Stop treating probability thresholds as the only policy form. Ask:

```text
What are the best 5, 10, 20, or 50 candidates per day?
```

This can be more robust when market base rates drift and absolute model
probabilities are unstable.

### Abstention / confidence bands

Trade only when the model is far from its decision boundary, and route the
middle to no-trade, review, or watch. This helps when a small
high-confidence slice is strong but precision falls apart as volume expands.

### Dedicated false-positive labeling

If the blocker is "organic-looking losers," create more specific labels for
that enemy. Possible phenotypes:

```text
organic_looking_failed_pump
fake_participation
early_pump_no_followthrough
liquidity_or_holder_trap
```

The goal is to stop training against a giant generic negative class when the
practical failure mode is much narrower.

### Prediction-time tradeoff

Test whether later prediction cutoffs improve precision enough to justify
lost entry upside:

```text
T+3min
T+4min
T+5min
```

The question is whether a slightly later signal separates clean organic
winners from organic-looking failures more reliably than T+2.

### Exit / loss-side policy

The conservative toy model treats every non-organic trade as a full loss.
That is a useful hard stress test, but it may be harsher than a real
execution policy. Potential loss-side levers:

- timeout exits;
- partial stop-losses;
- early follow-through checks;
- smaller initial sizing with scale-in only after confirmation.

This does not fix model precision, but it can change the economics enough to
make a marginal ranking surface actionably positive.

### Solver-first policy search

Use the policy-search optimizer as the front door for threshold, band, gate,
and top-k selection. The goal is to replace emotional hand tuning with:

```text
declared score surface
declared objective
declared constraints
mechanical frontier search
candidate policy cards
```

This makes no-go outcomes sharper and positive outcomes easier to validate.

## Preferred order after a no-go

If direct clean-organic rankers and the current cascade both fail, start
with:

1. Constrained blend / soft funnel.
2. Budgeted top-k policy.
3. Heuristic prefilter plus smaller-world model.
4. False-positive phenotype labeling.
5. T+3/T+4 timing tradeoff.
6. Exit-policy economics.

This order prefers fast information gain before heavier label or execution
work.

## Interpretation guardrails

- Do not treat manipulated winners as clean positives.
- Do not let pump-potential fully compensate for manipulation, OOD, or
  viability risk.
- Do not promote tiny one-off top-k curiosities as policies.
- Do not treat a failed threshold sweep as proof that the underlying signal is
  gone.
- Do not optimize old Pull A-D rows without fresh-day or fold-safe validation
  before promotion.
