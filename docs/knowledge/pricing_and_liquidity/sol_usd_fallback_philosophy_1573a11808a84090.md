---
id: 1573a11808a84090
kind: kb
title: "SOL/USD Price Feed — Fallback Philosophy & System Behavior"
created: 2025-01-20
updated: 2026-05-04
domain: technical
subsystem: pricing_and_liquidity
doc_role: concept
canon_status: current
summary: "Why the SOL/USD feed returns `None` rather than degraded fallbacks: fail-safe alignment with Helios's high-risk strategy."
tags: [pricing, oracle, sol, fallback, fail-safe, philosophy]
projects: [project_helios]
code_paths:
  - helios/pricing/
anchors:
  - id: 1573a11808a84090-CQ
    key: core-question
    heading: "3. Core Question: Where Should the System Fail?"
  - id: 1573a11808a84090-INV
    key: invariants
    heading: "4. Strategy Invariants & Implications"
---

# Knowledge Base – SOL/USD Price Feed Fallback Philosophy

## 0. Overview

**Summary:**  
Documents the philosophical decision to return `None` when price data is unavailable rather than providing degraded fallbacks, creating a natural fail-safe behavior aligned with Helios's high-risk/high-reward trading strategy.

**Scope:**  
System-wide behavior during price data unavailability, service-layer responses, and alignment with the asymmetric trading strategy.

---

## 1. Definitions & Terminology

- **Canary** — Internal SOL/USD price derived from a committee of deep SOL/stable pools (multi‑pool on‑chain oracle maintained by the RPC pipeline and `PriceOracle`)
- **External** — SOL/USD price from CoinGecko API (or similar vendor), used only for offline/backfill tooling and non‑critical conversions; no longer used in `get_best_effort_sol_usd()` on the live trading path
- **Asymmetric Strategy** — High-risk positions targeting 10-100x returns, accepting 99% loss rate
- **Forced Sell** — Liquidation based on stale/incorrect data rather than ML signals
- **Optionality** — Preserving the possibility of recovery by holding positions

---

## 2. Background & Context

Project Helios employs an asymmetric moonshot strategy where:
- Positions target extreme multiples (10-100x returns)
- Individual position loss is acceptable (99% expected failure rate)
- Forced/panic sells guarantee total loss
- Holding through uncertainty preserves recovery potential

This context fundamentally shapes how the system should behave when price data becomes unavailable.

---

## 3. Core Question: Where Should the System Fail?

When facing total price data failure (no functioning multi‑pool oracle and no reliable backup price), we're in one of:

1. **Solana chain outage** (e.g., Feb 2024, 5-hour outage)
   - Trades cannot execute anyway
   - Jupiter needs prices to route
   - Best action: Wait for recovery

2. **Total network partition**
   - System is isolated from external world
   - No meaningful actions possible
   - Best action: Preserve state

3. **Catastrophic local failure**
   - Bigger problems than trading
   - System integrity compromised
   - Best action: Fail safe

In ALL scenarios, attempting trades with stale data is worse than inaction.

---

## 4. Strategy Invariants & Implications

### Key Invariant
**"Predictions are never changed once issued"**
- T+15m Frontier prediction stands regardless of subsequent events
- T+30m Exit multiplier is immutable once set
- No re-evaluation based on post-outage conditions

### Strategic Implications
- **Forced sells = 99% guaranteed loss** (breaks the asymmetric bet)
- **Holding = preserves optionality** (can still hit 100x on recovery)  
- **Missing new entries = acceptable opportunity cost** (safety > FOMO)

This leads to the core principle: **Uncertainty should halt new actions, not force exits.**

---

## 5. How the Fallback Cascade Works

### Price Oracle Behavior
```python
def get_best_effort_sol_usd() -> Optional[float]:
    # Returns actual price or None – no degraded fallbacks and no vendor dependency
    canary = self.get_canary_with_confidence()
    if not canary:
        return None  # Signal "I don't know" clearly

    price, ts, confidence, pools_used = canary
    if price is not None and confidence != "NONE":
        return float(price)

    return None  # Confidence too low or price missing
```

### Service Layer Responses

**Pipeline Service:**
- Continues collecting all available data
- Logs degraded state but doesn't halt
- Maintains heartbeat showing "alive but degraded"
- Natural behavior - collection != decision-making

**Prediction Service:**
- Skips predictions when price is None
- Cannot compute features without SOL price
- Natural halt - no special handling needed
- Queued for retry when prices return

**Trading Service:**
- `trading:paused` prevents new entries (via canary guard)
- Existing positions held (cannot execute without prices anyway)
- When prices return, honors original exit predictions
- Natural safety - inaction over wrong action

---

## 6. Why Not Graduated Fallbacks?

Initially considered fallback chain:
1. External (fresh) → 
2. Canary (fresh) → 
3. Database last-known-good → 
4. Hardcoded constant

**Rejected because:**
- Each fallback degrades decision quality
- Stale prices in volatile crypto are meaningless
- Creates false confidence in bad data
- Complexity without value

**Exception: Display-only fallback**
```python
def get_sol_usd_display() -> float:
    # For UI/logs ONLY - never for trading decisions
    return get_best_effort_sol_usd() or SOL_USD_FALLBACK_DISPLAY
```

---

## 7. Understanding the Canary's Role

The canary is now the **primary** SOL/USD source for live trading:

1. **Committee‑derived price** → Aggregates SOL/USD from a fixed committee of deep Raydium SOL/USDC and SOL/USD1 pools via median + outlier rejection, with USD1‑peg validation.
2. **Confidence signal** → Exposes confidence levels (`HIGH`/`MEDIUM`/`LOW`/`NONE`) and per‑pool inclusion metrics for observability and future risk controls.
3. **Failure signal** → Returns `None` (or `confidence="NONE"`) when the committee cannot produce a trustworthy price (e.g., all pools stale or deeply inconsistent).

The historical divergence guard vs CoinGecko is currently neutralised: external vendor prices are no longer part of the live decision path. The canary's job is to:
- Provide a venue‑aligned on‑chain SOL/USD price.
- Clearly signal uncertainty by returning `None` instead of degrading to stale or vendor‑only data.

---

## 8. System Philosophy Alignment

This approach aligns with Helios's core principles:

**"Sophisticated Simplicity"**
- Simple rule: No data = No action
- No complex fallback chains
- Each service behaves naturally

**"Fail Safe, Not Fail Operational"**
- Safety through inaction
- Preserves capital during uncertainty
- Clear degraded states

**"PostgreSQL as Message Bus"**
- Null price naturally prevents message creation
- No special "degraded message" types
- Database state remains consistent

---

## 9. Operational Benefits

1. **Clear failure modes** - None is unambiguous
2. **Natural service degradation** - No special handlers needed
3. **Preserves optionality** - Positions can still recover
4. **Reduces false confidence** - No decisions on bad data
5. **Simplifies debugging** - Clear when/why system halted

---

## 10. FAQ

**Q: What if Solana is fine but our connection is broken?**  
A: Same principle applies - we can't verify prices, so we shouldn't trade. The opportunity cost of missing trades is acceptable vs. the risk of bad trades.

**Q: Shouldn't we try to stay operational during outages?**  
A: "Operational" with bad data is worse than "safely paused". Our asymmetric strategy amplifies the cost of wrong decisions.

**Q: What about positions opened just before an outage?**  
A: They retain their original predictions. When data returns, exit logic resumes with fresh prices but original multipliers.

---

## 11. References

- Proto-spec: not distributed "Central SOL/USD Feed"
- Implementation: not distributed "Central SOL/USD Feed Implementation"
- Analysis: not distributed "Implementation Analysis"
- ADR-056: USDC-only trading strategy (reinforces hold vs. panic-sell)
