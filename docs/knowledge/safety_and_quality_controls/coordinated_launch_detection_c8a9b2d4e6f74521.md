---
id: c8a9b2d4e6f74521
kind: kb
title: "Coordinated Launch Pattern Detection — Pool Labeller"
created: 2025-12-08
updated: 2026-08-03
domain: technical
subsystem: safety_and_quality_controls
doc_role: concept
canon_status: current
summary: "Heuristic labels applied to pools by the Pool Labeller for coordinated-launch detection. Works in tandem with the Reaper, which consumes labels and makes kill decisions."
tags: [labeller, reaper, scam, detection, heuristic, coordinated]
projects: [project_helios]
code_paths:
  - helios/labeller/
  - helios/scam_gate/
links:
  - rel: see_also
    id: f3477539f5de4630
    note: "KB — Coordinated Launch Patterns (Potemkin Pool & Staircase)"
---

# KB: Coordinated Launch Pattern Detection (Pool Labeller)

## Overview

The Pool Labeller is a background worker that applies heuristic labels to pools for coordinated launch pattern detection. It works in tandem with the Reaper, which consumes labels and makes kill decisions.

**Key insight:** High initial liquidity is **inverse** to genuine memecoin behavior. A genuine creator WANTS low liquidity (price moons easily → excitement → viral). A coordinated schemer WANTS high liquidity (looks "safe" → attracts bigger fish → enables extraction).

## Architecture

### Separation of Concerns

```
Discovery → Structural criteria (hard facts, binary)
    ↓
Labeller → Applies heuristic labels (annotation only, no status change)
    ↓
Reaper   → Kills pools based on principles (consumes labels, makes decisions)
```

**Why this matters:**
- **Composable rules:** "Kill if flagA AND flagB" requires both labels to exist first
- **Evolvable:** Change kill logic without touching labelling code
- **Observable:** Query "pools with label X that weren't killed because no label Y"
- **Testable:** Labeller is pure (data → labels), Reaper is pure (labels → decision)

### NULL Semantics

Labels have three states:

| Value | Meaning |
|-------|---------|
| `NULL` | Not evaluated (heuristic not applicable to this program, or pool not yet processed) |
| `FALSE` | Evaluated, pattern NOT detected |
| `TRUE` | Evaluated, pattern DETECTED |

**How NULL interacts with kill principles:**
- `condition: "any"` → NULL is ignored (only TRUE triggers)
- `condition: "all"` → NULL is treated as "not satisfied"

**Example:** A Pump.fun pool has `label_supply_outside_pool = NULL` (not applicable). Any principle requiring this label will not match.

## Heuristics

### Implemented (Phase 1 - O(1) checks)

| Heuristic | What it detects | Applicable to |
|-----------|-----------------|---------------|
| `supply_outside_pool` | Majority of token supply never entered pool (pre-distribution) | Raydium V4, CPMM only |
| `high_initial_liquidity` | Initial LP > $50K USD (inverse memecoin behavior) | All AMMs |

### Stubbed (Phase 2 - needs swap data)

| Heuristic | What it detects | Status |
|-----------|-----------------|--------|
| `same_block_coordination` | Initialize2 and whale buy share same slot | Needs swap_transactions query |
| `supply_drain` | First N swaps drain >90% of tokens | Needs swap_transactions query |

### Deferred (needs DEPOSIT capture)

| Heuristic | What it detects | Status |
|-----------|-----------------|--------|
| `post_inception_lp_add` | Large LP add after grace period (staircase scheme) | Needs VolumeCollector changes |

## Kill Principles

Defined in `helios/labeller/__init__.py`, evaluated by Reaper in order:

```python
KILL_PRINCIPLES = [
    # Instant kills: any single high-confidence signal
    {"condition": "any", "labels": ["same_block_coordination", "supply_drain"], ...},
    
    # Combination kill: high liquidity + post-inception LP add
    {"condition": "all", "labels": ["high_initial_liquidity", "post_inception_lp_add"], ...},
    
    # Standalone: majority supply outside pool
    {"condition": "any", "labels": ["supply_outside_pool"], ...},
]
```

## Database Schema

### Label columns (set by Labeller)

```sql
label_same_block_coordination  BOOLEAN
label_supply_drain             BOOLEAN
label_supply_outside_pool      BOOLEAN
label_high_initial_liquidity   BOOLEAN
label_post_inception_lp_add    BOOLEAN
labels_evaluated_at            TIMESTAMPTZ
labels_meta                    JSONB
```

### Provenance columns (set by Reaper on kill)

```sql
coordinated_pattern      VARCHAR(32)   -- 'potemkin', 'staircase', 'pre_distribution'
coordinated_reason       VARCHAR(48)   -- 'instant_kill_potemkin', 'supply_outside_pool', etc.
coordinated_detected_at  TIMESTAMPTZ
coordinated_meta         JSONB
```

## Configuration

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `LABELLER_ENABLED` | `false` | Master switch for label generation; disabled by default until coordinated kills are intentionally enabled |
| `LABELLER_INTERVAL_SECONDS` | `60` | Cycle interval |
| `LABELLER_BATCH_SIZE` | `100` | Pools per cycle |
| `LABELLER_MAX_AGE_HOURS` | `4` | Max pool age to consider |
| `LABELLER_DRY_RUN` | `true` | Log only, no DB writes (defaulted to true for safety) |
| `LABELLER_RE_EVAL_INTERVAL_SECONDS` | `60` | Re-check interval for young pools that were already evaluated once |
| `REAPER_DRY_RUN` | `false` | Reaper dry-run mode for the pool reaper overall; coordinated kills still depend on persisted labels |

### Heuristic Thresholds

Defined in `helios/labeller/__init__.py`:

```python
"supply_outside_pool": {"threshold": 0.20}        # Flag if <20% of supply in pool
"high_initial_liquidity": {"threshold_usd": 50000}  # Flag if initial LP > $50K
```

## File Structure

```
helios/
├── labeller/
│   └── __init__.py              # HEURISTIC_DEFINITIONS, KILL_PRINCIPLES, LABELLER_SETTINGS
├── workers/
│   ├── pool_labeller.py         # Labeller worker
│   └── reaper.py                # Extended with _process_coordinated_patterns()
├── database/
│   └── reaper.py                # get_labelled_candidates(), reap_coordinated_pattern()
└── orchestrator/
    └── rpc_pipeline_orchestrator.py  # Wires up Labeller

scripts/migrations/versions/
├── reaper_20251126.py           # Reaper provenance columns  
├── labels_20251208.py           # Label columns
└── coordinated_20251208.py      # Coordinated kill provenance columns
```

## Deployment Status (as of 2025-12-09)

- ✅ **Feature merged to main branch**
- ✅ **All migrations applied** (revision: `coordinated_20251208`)
- ✅ **Dry-run mode enabled by default** for safety (both Labeller and Reaper)
- ✅ **Token supply data enrichment** completed (zero additional RPC calls)
- ⚠️ **Phase 2 heuristics** (same_block_coordination, supply_drain) stubbed - need swap data
- ⚠️ **Phase 3 heuristic** (post_inception_lp_add) deferred - needs DEPOSIT capture

### Testing Checklist

1. Monitor logs for:
   - `LABELLER_CYCLE candidates=N` - shows evaluation activity
   - `DRY_RUN would label pool=X labels={...}` - shows what would be labeled
   - `REAPER_DRY_RUN coordinated_kill pool=X pattern=Y` - shows what would be killed

2. After observing dry-run behavior, enable incrementally:
   - First: Set `LABELLER_DRY_RUN=false` to start applying labels
   - Monitor label distribution with operational queries
   - Then: Set `REAPER_DRY_RUN=false` to enable coordinated kills

## Operational Queries

### Check recent coordinated kills

```sql
SELECT pool_address, coordinated_pattern, coordinated_reason, 
       coordinated_detected_at, coordinated_meta
FROM pools
WHERE coordinated_pattern IS NOT NULL
ORDER BY coordinated_detected_at DESC
LIMIT 20;
```

### Distribution of kill reasons

```sql
SELECT coordinated_pattern, coordinated_reason, COUNT(*)
FROM pools
WHERE coordinated_pattern IS NOT NULL
GROUP BY coordinated_pattern, coordinated_reason;
```

### Pools with labels but not killed (for tuning)

```sql
SELECT pool_address, label_supply_outside_pool, label_high_initial_liquidity,
       labels_meta, created_at
FROM pools
WHERE labels_evaluated_at IS NOT NULL
  AND status = 'ACTIVE'
  AND (label_supply_outside_pool = TRUE OR label_high_initial_liquidity = TRUE)
ORDER BY created_at DESC
LIMIT 20;
```

### Label distribution

```sql
SELECT 
    label_supply_outside_pool,
    label_high_initial_liquidity,
    COUNT(*) 
FROM pools 
WHERE labels_evaluated_at IS NOT NULL
GROUP BY label_supply_outside_pool, label_high_initial_liquidity;
```

## Pump.fun Carve-out

The `supply_outside_pool` heuristic is **not applicable** to Pump.fun pools because:

1. Pump.fun uses a bonding curve mechanism for fair launch
2. Tokens are distributed to buyers DURING bonding curve phase
3. When token "graduates" to PumpSwap/Raydium, supply is already legitimately distributed
4. This is NOT hidden pre-distribution — it's the intended mechanic

The heuristic's `applicable_programs` excludes Pump.fun, so those pools get `label_supply_outside_pool = NULL`.

## Dependencies

The `supply_outside_pool` heuristic depends on token supply data being populated. This was added in the **Token Supply Data Enrichment** work:

- `DecimalsCache` extracts supply from `getMultipleAccounts` response (zero additional RPC calls)
- Supply stored in `tokens.supply` column
- Private token-supply backfill helper available in the operator workspace
  (not distributed)

## Future Work

### Phase 2: Transaction-based heuristics

1. Query `swap_transactions` for first N swaps per pool
2. Implement `same_block_coordination` (check if swap.slot == pool.open_slot)
3. Implement `supply_drain` (sum token outflows vs init_coin_amount)

### Phase 3: DEPOSIT capture

1. Extend VolumeCollector to not filter DEPOSIT instructions
2. Persist LP events to new table or extend swap_transactions
3. Implement `post_inception_lp_add` heuristic

## References

- Original design and labeller evidence: private artifacts withheld
- Coordinated Launch Patterns KB: @doc[f3477539f5de4630]
