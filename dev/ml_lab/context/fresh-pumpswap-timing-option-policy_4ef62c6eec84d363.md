---
id: 4ef62c6eec84d363
alias: "exclude ramp brick suit essay ranch"
kind: note
title: "Fresh PumpSwap Timing Option Policy"
created: 2026-05-03
updated: 2026-05-03
status: draft
summary: "Research note on why T+3/T+5 timing optionality matters only if T+3 can support an honest ex-ante wait/buy/pass prediction policy, with canonical resolved-label status."
tags: [fresh-pumpswap, ml-lab, timing, policy, t3, t5]
---

# Fresh PumpSwap Timing Option Policy

## So What

Fresh PumpSwap T+3/T+5 readiness suggests that a strict single-minute entry
cutoff can leave pools on the table. Some pools clear high return thresholds
only under one timing assumption, because changing the entry minute changes both
the entry denominator and the remaining realizable path.

This is potentially important, but it is not automatically tradable. A T+5-only
winner is only useful if there is an ex-ante signal at or before T+3 that says
"wait" rather than "buy now" or "pass." Without such a signal, the T+3/T+5 union
is an oracle diagnostic rather than a deployable policy.

## Current Observation

The T+n readiness target matrix showed more T+3 threshold clearers than T+5
threshold clearers, which fits the intuition that earlier entry often preserves
more of the upside path. The union of T+3 and T+5 clearers is still larger than
either timing alone, because T+5 can add pools where a later entry lands closer
to a local trough before a subsequent rebound.

A versioned reviewer-authored delta source is resolved through the label
manifest. Row-level data, source filenames, cohort counts, and the resolved
matrix are withheld from this reference release.

Canonical clean-organic winner counts:

- Original cutoff `r_realizable >= 3.78069219681134`: T+3 89, T+5 67,
  either T+3/T+5 101.
- Practical floor `r_realizable >= 3.49`: T+3 99, T+5 80, either T+3/T+5
  114.
- `r_realizable >= 3.5`: T+3 98, T+5 79, either T+3/T+5 112.
- `r_realizable >= 4.0`: T+3 77, T+5 58, either T+3/T+5 90.

Conceptual timing buckets:

- `T+3-only`: the meaningful move is still reachable from T+3 but gone or too
  small by T+5.
- `T+5-only`: T+5 lands on a better entry denominator, often after early chop,
  drawdown, or scammy-looking compression, and the pool later rebounds enough.
- `T+3-and-T+5`: the upside path is broad enough that both entry assumptions
  clear the threshold.

## Policy Interpretation

The research question is not "which fixed cutoff wins in hindsight?" The better
question is whether ML Lab can learn a timing-aware decision at T+3:

```text
At T+3:
  buy now
  wait / re-evaluate at T+5
  pass
```

That framing treats timing as an action. T+5-only winners become evidence for a
possible wait policy only if their wait-worthiness is visible from pre-T+3
features. Otherwise they remain an ex-post artifact.

## T+2 Versus T+3 Hypothesis

T+2 should not be treated as disproving Fresh PumpSwap alpha. The stronger
interpretation is that T+2 showed there may be alpha and potential profitability,
but eight 15-second windows were not enough to produce a prediction surface with
enough certainty for a usable policy.

T+3 gives twelve 15-second windows instead of eight. That is a substantial
increase in observed early behavior. The working hypothesis is that T+3 may
retain enough economic upside while adding enough pre-entry evidence to make an
honest predictor, abstention band, or wait policy viable.

## Required Burden Of Proof

A timing-aware policy should only be treated as meaningful if it passes these
checks:

- The T+3 feature set can predict buy-now versus wait versus pass without using
  post-T+3 information.
- T+5-only wins are not selected by hindsight trough detection.
- Full PnL simulations include the full candidate denominator, including
  scammy `no_realizable_peak` pools as "if invested, full loss / no valid exit."
- Results separate oracle timing union, fixed T+3, fixed T+5, and learned
  wait-policy performance.
- The learned policy survives honest validation outside the tuning surface.

## Rejected Shortcut

Do not treat `max(T+3, T+5)` as a deployable target by itself. That target is an
oracle upper bound unless the policy also proves it could choose the timing
before observing the later price path.
