# helios/labeller/__init__.py
"""
Helios Pool Labeller - heuristic detection for coordinated launch patterns.

This module contains:
- HEURISTIC_DEFINITIONS: Per-heuristic config with program applicability
- KILL_PRINCIPLES: Rules for Reaper to consume labels
- LABELLER_SETTINGS: Operational settings

Design notes:
- Heuristics declare their own applicability (which programs they apply to)
- Kill principles are program-agnostic (they only consume labels)
- NULL labels mean "not applicable" — principles handle this gracefully

NULL Semantics:
- NULL  = Not evaluated (heuristic not applicable to this program, or not yet processed)
- FALSE = Evaluated, pattern NOT detected
- TRUE  = Evaluated, pattern DETECTED

How NULL interacts with kill principles:
- condition "any": NULL is ignored (only TRUE triggers)
- condition "all": NULL means condition not satisfied
"""

from typing import Dict, List, Any

from helios.constants import (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
)

# Use the default constants directly (AppConfig will handle env overrides at runtime)
RAYDIUM_V4_PROGRAM = RAYDIUM_V4_PROGRAM_DEFAULT
RAYDIUM_CPMM_PROGRAM = RAYDIUM_CPMM_PROGRAM_DEFAULT
PUMPSWAP_AMM_PROGRAM = PUMPSWAP_AMM_PROGRAM_DEFAULT


# ---------------------------------------------------------------------------
# Heuristic Definitions
# ---------------------------------------------------------------------------
# Each heuristic declares:
#   - enabled: Master switch
#   - applicable_programs: "*" for all, or list of program IDs
#   - params: Heuristic-specific thresholds
#
# If a heuristic is not applicable to a pool's program, the label stays NULL.
# ---------------------------------------------------------------------------

HEURISTIC_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "same_block_coordination": {
        "enabled": True,
        "applicable_programs": "*",  # Applies to all AMMs
        "params": {
            "min_value_usd": 1000,  # Minimum swap value to count as "whale"
            "lookback_swaps": 10,  # Check first N swaps
        },
    },
    "supply_drain": {
        "enabled": True,
        "applicable_programs": "*",  # Applies to all AMMs
        "params": {
            "threshold": 0.90,  # Fraction of supply drained to trigger
            "lookback_swaps": 10,  # Check first N swaps
        },
    },
    "supply_outside_pool": {
        "enabled": True,
        # NOT applicable to Pump.fun — their bonding curve mechanic means
        # supply is legitimately distributed before pool graduation.
        "applicable_programs": [RAYDIUM_V4_PROGRAM, RAYDIUM_CPMM_PROGRAM],
        "params": {
            "threshold": 0.20,  # Ratio below which to flag (20% in pool = 80% outside)
        },
    },
    "high_initial_liquidity": {
        "enabled": True,
        "applicable_programs": "*",  # Applies to all AMMs
        "params": {
            "threshold_usd": 50000,  # Initial LP above this = suspicious
        },
    },
    "post_inception_lp_add": {
        "enabled": False,  # DEFERRED: Requires DEPOSIT instruction capture
        # NOT applicable to Pump.fun — their LP mechanics differ.
        "applicable_programs": [RAYDIUM_V4_PROGRAM, RAYDIUM_CPMM_PROGRAM],
        "params": {
            "grace_period_seconds": 120,  # Ignore ADDs in first 2 minutes
            "single_add_threshold_usd": 5000,  # Any single ADD above this = suspicious
        },
    },
}


# ---------------------------------------------------------------------------
# Kill Principles
# ---------------------------------------------------------------------------
# Evaluated by Reaper in order. First matching principle triggers a kill.
#
# Conditions:
#   - "any": Kill if ANY of the listed labels is TRUE
#   - "all": Kill if ALL of the listed labels are TRUE
#
# NULL handling:
#   - "any": NULL labels are ignored (only TRUE triggers)
#   - "all": NULL labels mean condition is NOT satisfied
# ---------------------------------------------------------------------------

KILL_PRINCIPLES: List[Dict[str, Any]] = [
    # Instant kills: any single high-confidence signal
    {
        "condition": "any",
        "labels": ["same_block_coordination", "supply_drain"],
        "pattern": "potemkin",
        "reason": "instant_kill_potemkin",
    },
    # Combination kill: high liquidity + post-inception LP add = staircase
    {
        "condition": "all",
        "labels": ["high_initial_liquidity", "post_inception_lp_add"],
        "pattern": "staircase",
        "reason": "high_liq_plus_lp_add",
    },
    # Standalone: majority supply outside pool = pre-distribution
    {
        "condition": "any",
        "labels": ["supply_outside_pool"],
        "pattern": "pre_distribution",
        "reason": "supply_outside_pool",
    },
]


# ---------------------------------------------------------------------------
# Operational Settings
# ---------------------------------------------------------------------------

LABELLER_SETTINGS: Dict[str, Any] = {
    "enabled": True,
    "interval_seconds": 60,  # Run every 60 seconds
    "batch_size": 100,  # Pools per cycle
    "max_age_hours": 4,  # Don't bother labelling pools older than this
    "dry_run": True,  # If True, log only, no DB writes
    "re_eval_young_pools": True,  # Re-evaluate pools < 1 hour old
    "re_eval_interval_seconds": 60,  # How often to re-evaluate young pools
}
