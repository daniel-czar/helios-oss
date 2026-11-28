---
id: 4ef62c6eec84d363
alias: "exclude ramp brick suit essay ranch"
kind: note
title: "Fresh PumpSwap Timing Option Policy"
created: 2026-05-03
updated: 2026-11-28
status: draft
summary: "Research note on why T+3/T+5 timing optionality matters only if T+3 can support an honest ex-ante wait/buy/pass prediction policy, with canonical resolved-label status."
tags: [fresh-pumpswap, ml-lab, timing, policy, t3, t5]
---

# Fresh PumpSwap timing option policy

Fresh PumpSwap T+3/T+5 readiness suggests that a strict single-minute entry
cutoff can leave pools on the table. Some pools clear high return thresholds
only under one timing assumption, because changing the entry minute changes
both the entry denominator and the remaining realizable path. This note
records that observation and the conditions under which it could become a
tradable policy.

## Observation

The T+n readiness target matrix showed more T+3 threshold clearers than T+5
threshold clearers, which fits the intuition that earlier entry often
preserves more of the upside path. The union of T+3 and T+5 clearers is still
larger than either timing alone, because T+5 can add pools where a later entry
lands closer to a local trough before a subsequent rebound.

Canonical clean-organic winner counts:

| Threshold | T+3 | T+5 | Either T+3/T+5 |
| :-- | --: | --: | --: |
| Original cutoff `r_realizable >= 3.78069219681134` | 89 | 67 | 101 |
| Practical floor `r_realizable >= 3.49` | 99 | 80 | 114 |
| `r_realizable >= 3.5` | 98 | 79 | 112 |
| `r_realizable >= 4.0` | 77 | 58 | 90 |

A versioned reviewer-authored delta source is resolved through the label
manifest. Row-level data, source filenames, cohort counts, and the resolved
matrix are withheld from this reference release.

Conceptual timing buckets:

| Bucket | Meaning |
| :-- | :-- |
| `T+3-only` | The meaningful move is still reachable from T+3 but gone or too small by T+5. |
| `T+5-only` | T+5 lands on a better entry denominator, often after early chop, drawdown, or scammy-looking compression, and the pool later rebounds enough. |
| `T+3-and-T+5` | The upside path is broad enough that both entry assumptions clear the threshold. |

## Timing as an action

The observation is potentially important, but it is not automatically
tradable. The research question is not "which fixed cutoff wins in
hindsight?" but whether ML Lab can learn a timing-aware decision at T+3:

```text
At T+3:
  buy now
  wait / re-evaluate at T+5
  pass
```

T+5-only winners become evidence for a possible wait policy only if their
wait-worthiness is visible from pre-T+3 features. Without such an ex-ante
signal they remain an ex-post artifact, and the T+3/T+5 union is an oracle
diagnostic rather than a deployable policy.

## T+2 versus T+3

T+2 should not be treated as disproving Fresh PumpSwap alpha. The stronger
interpretation is that T+2 showed there may be alpha and potential
profitability, but eight 15-second windows were not enough to produce a
prediction surface with enough certainty for a usable policy.

T+3 gives twelve 15-second windows instead of eight, a substantial increase in
observed early behavior. The working hypothesis is that T+3 may retain enough
economic upside while adding enough pre-entry evidence to make an honest
predictor, abstention band, or wait policy viable.

## Required burden of proof

A timing-aware policy is meaningful only if it passes these checks:

- The T+3 feature set can predict buy-now versus wait versus pass without
  using post-T+3 information.
- T+5-only wins are not selected by hindsight trough detection.
- Full PnL simulations include the full candidate denominator, including
  scammy `no_realizable_peak` pools as "if invested, full loss / no valid
  exit."
- Results separate oracle timing union, fixed T+3, fixed T+5, and learned
  wait-policy performance.
- The learned policy survives honest validation outside the tuning surface.

## Rejected shortcut

Do not treat `max(T+3, T+5)` as a deployable target by itself. That target is
an oracle upper bound unless the policy also proves it could choose the timing
before observing the later price path.
