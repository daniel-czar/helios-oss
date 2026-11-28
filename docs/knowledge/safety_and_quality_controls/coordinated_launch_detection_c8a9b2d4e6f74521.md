---
id: c8a9b2d4e6f74521
kind: kb
title: "Coordinated Launch Pattern Detection — Pool Labeller"
created: 2025-12-08
updated: 2026-11-28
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

# Coordinated launch detection (pool labeller)

The Pool Labeller is a background worker that applies heuristic labels to
pools to detect coordinated launch patterns (@doc[f3477539f5de4630]). It
works in tandem with the Reaper, which consumes the labels and makes the kill
decisions.

Key observation: high initial liquidity is the **inverse** of genuine
memecoin behavior. A genuine creator wants low liquidity, so the price moons
easily, which creates excitement and goes viral. A coordinated schemer wants high liquidity, so the pool looks "safe",
attracts bigger fish and enables extraction.

## Separation of concerns

```
Discovery → Structural criteria (hard facts, binary)
    ↓
Labeller → Applies heuristic labels (annotation only, no status change)
    ↓
Reaper   → Kills pools based on principles (consumes labels, makes decisions)
```

Keeping labelling and killing apart makes the rules:

- **composable**: "kill if flagA AND flagB" requires both labels to exist
  first;
- **evolvable**: kill logic changes without touching labelling code;
- **observable**: you can query "pools with label X that weren't killed
  because no label Y";
- **testable**: the Labeller is pure (data → labels) and the Reaper is pure
  (labels → decision).

## Label values

| Value | Meaning |
| :-- | :-- |
| `NULL` | Not evaluated (heuristic not applicable to this program, or pool not yet processed) |
| `FALSE` | Evaluated, pattern NOT detected |
| `TRUE` | Evaluated, pattern DETECTED |

In a kill principle with `condition: "any"`, NULL is ignored and only TRUE
triggers. With `condition: "all"`, NULL is treated as "not satisfied".

**Pump.fun carve-out.** `supply_outside_pool` is not applicable to Pump.fun
pools. Pump.fun launches through a bonding curve that distributes tokens to
buyers during the curve phase, so when a token "graduates" to PumpSwap or
Raydium its supply is already legitimately distributed. That is the intended
mechanic, not hidden pre-distribution. The heuristic's `applicable_programs`
excludes Pump.fun, so those pools get `label_supply_outside_pool = NULL`, and
any principle requiring this label does not match them.

## Heuristics

| Heuristic | What it detects | Status |
| :-- | :-- | :-- |
| `supply_outside_pool` | Majority of token supply never entered the pool (pre-distribution) | Implemented (phase 1, O(1) check) |
| `high_initial_liquidity` | Initial LP > $50K USD (inverse memecoin behavior) | Implemented (phase 1, O(1) check) |
| `same_block_coordination` | Initialize2 and a whale buy share the same slot | Stubbed (phase 2) |
| `supply_drain` | First N swaps drain >90% of tokens | Stubbed (phase 2) |
| `post_inception_lp_add` | Large LP add after the grace period (Staircase Scheme) | Deferred (phase 3) |

`supply_outside_pool` applies to Raydium V4 and CPMM only;
`high_initial_liquidity` applies to all AMMs. The other heuristics need:

- **Phase 2, swap data:** query `swap_transactions` for the first N swaps per
  pool; implement `same_block_coordination` by checking whether
  `swap.slot == pool.open_slot`, and `supply_drain` by summing token
  outflows against `init_coin_amount`.
- **Phase 3, DEPOSIT capture:** extend VolumeCollector so it stops filtering
  DEPOSIT instructions, persist LP events to a new table or extend
  `swap_transactions`, then implement `post_inception_lp_add`.

`helios/labeller/__init__.py` defines the thresholds:

```python
"supply_outside_pool": {"threshold": 0.20}        # Flag if <20% of supply in pool
"high_initial_liquidity": {"threshold_usd": 50000}  # Flag if initial LP > $50K
```

## Kill principles

`helios/labeller/__init__.py` also defines the kill principles, which the
Reaper evaluates in order:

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

## Database schema

Label columns, set by the Labeller:

```sql
label_same_block_coordination  BOOLEAN
label_supply_drain             BOOLEAN
label_supply_outside_pool      BOOLEAN
label_high_initial_liquidity   BOOLEAN
label_post_inception_lp_add    BOOLEAN
labels_evaluated_at            TIMESTAMPTZ
labels_meta                    JSONB
```

Provenance columns, set by the Reaper on a kill:

```sql
coordinated_pattern      VARCHAR(32)   -- 'potemkin', 'staircase', 'pre_distribution'
coordinated_reason       VARCHAR(48)   -- 'instant_kill_potemkin', 'supply_outside_pool', etc.
coordinated_detected_at  TIMESTAMPTZ
coordinated_meta         JSONB
```

## Configuration

| Variable | Default | Description |
| :-- | :-- | :-- |
| `LABELLER_ENABLED` | `false` | Master switch for label generation; disabled by default until coordinated kills are intentionally enabled |
| `LABELLER_INTERVAL_SECONDS` | `60` | Cycle interval |
| `LABELLER_BATCH_SIZE` | `100` | Pools per cycle |
| `LABELLER_MAX_AGE_HOURS` | `4` | Max pool age to consider |
| `LABELLER_DRY_RUN` | `true` | Log only, no DB writes (defaulted to true for safety) |
| `LABELLER_RE_EVAL_INTERVAL_SECONDS` | `60` | Re-check interval for young pools that were already evaluated once |
| `REAPER_DRY_RUN` | `false` | Reaper dry-run mode for the pool reaper overall; coordinated kills still depend on persisted labels |

## Enabling coordinated kills

Before step 1, set `REAPER_DRY_RUN=true` (default `false`); otherwise
coordinated kills start as soon as step 2 writes labels. The procedure also
assumes `LABELLER_ENABLED=true` (default `false`).

1. Watch the dry-run logs:
   - `LABELLER_CYCLE candidates=N` shows evaluation activity;
   - `DRY_RUN would label pool=X labels={...}` shows what would be labelled;
   - `REAPER_DRY_RUN coordinated_kill pool=X pattern=Y` shows what would be
     killed.
2. Set `LABELLER_DRY_RUN=false` to start applying labels.
3. Monitor the label distribution with the operational queries below.
4. Set `REAPER_DRY_RUN=false` to enable coordinated kills.

## Operational queries

Recent coordinated kills:

```sql
SELECT pool_address, coordinated_pattern, coordinated_reason, 
       coordinated_detected_at, coordinated_meta
FROM pools
WHERE coordinated_pattern IS NOT NULL
ORDER BY coordinated_detected_at DESC
LIMIT 20;
```

Distribution of kill reasons:

```sql
SELECT coordinated_pattern, coordinated_reason, COUNT(*)
FROM pools
WHERE coordinated_pattern IS NOT NULL
GROUP BY coordinated_pattern, coordinated_reason;
```

Pools with labels but not killed (for tuning):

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

Label distribution:

```sql
SELECT 
    label_supply_outside_pool,
    label_high_initial_liquidity,
    COUNT(*) 
FROM pools 
WHERE labels_evaluated_at IS NOT NULL
GROUP BY label_supply_outside_pool, label_high_initial_liquidity;
```

## Supply data

`supply_outside_pool` depends on token supply data, added by the Token Supply
Data Enrichment work. `DecimalsCache` extracts supply from the
`getMultipleAccounts` response (zero additional RPC calls) and stores it in
the `tokens.supply` column. A private token-supply backfill helper is
available in the operator workspace (not distributed).

## Code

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
└── coordinated_provenance_20251208.py  # Coordinated kill provenance columns
```

As of 2025-12-09 all migrations were applied (revision
`coordinated_20251208`).

## References

- Original design and labeller evidence: private artifacts, withheld.
- Coordinated launch patterns: @doc[f3477539f5de4630].
