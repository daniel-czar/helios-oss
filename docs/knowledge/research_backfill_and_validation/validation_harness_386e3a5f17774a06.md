---
id: 386e3a5f17774a06
kind: kb
title: "Validation Harness — Full-Stack Pre-Production Testing"
created: 2025-12-11
updated: 2026-12-01
domain: technical
subsystem: research_backfill_and_validation
doc_role: concept
canon_status: current
summary: "Full-stack pre-production validation flow with bypass flags. Operational policy: AMM venue validation lives in canary/staging/predeploy, not recurring prod startup."
tags: [validation, harness, testing, predeploy, canary]
projects: [project_helios]
code_paths:
  - helios/validation/
anchors:
  - id: 4a7b2c9d5e8f1a3b
    key: architecture
    heading: "Architecture"
  - id: 6f8e9d2c1a5b4e7d
    key: bypass-flags
    heading: "Bypass flags"
---

# Validation harness

The validation harness (`helios.validation`) is a CLI tool that runs the whole
Helios pipeline, backfill → prediction → trading, against a test database
with real blockchain data, and reports how the system behaved. It uses no
mocks.

For AMM venue validation, the harness is one intentional rerun surface for
pre-production certification, not a recurring production-startup gate. The
detailed operator policy is not distributed.

## Architecture

The harness runs three phases in sequence. After each phase it checks the
expected database state and outputs:

```
Phase 1: BACKFILL (optional)
├─ Uses existing BackfillOrchestrator
├─ Fetches real blockchain data via Helius RPC
└─ Validates: pools exist, timeseries data sufficient

Phase 2: PREDICTIONS  
├─ Direct invocation of PredictionEngine (bypasses workers)
├─ Generates frontier (T+15m) predictions, and exit (T+30m) predictions
│  only when ENABLE_EXIT_MODEL_PREDICTIONS is true (default false)
└─ Validates: predictions generated for all eligible pools

Phase 3: TRADING (optional)
├─ Runs DecisionAndRiskEngine in dry-run mode
├─ Evaluates each prediction for buy/reject decision
└─ Validates: decisions logged with rejection reasons
```

**Design decision:** the harness invokes the engines directly rather than
simulating the workers, for determinism and speed.

## Bypass flags

Bypass flags switch off time-based guards so that historical data can be
tested. Each flag below is its own environment variable. The harness sets
each one to `true` in its own process unless the environment (shell or
`.env`) already gives it a value, so an explicit `false` keeps that guard on:

| Flag | Location | Effect |
| :-- | :-- | :-- |
| `SKIP_PREDICTION_TIME_WINDOW` | `database/prediction.py` | Ignores created_time bounds in candidate queries |
| `SKIP_LIQUIDITY_FRESHNESS_CHECK` | `trading/engine.py` | Bypasses the liquidity-data staleness rejection |
| `SKIP_PRICE_FRESHNESS_CHECK` | `trading/tasks/monitor.py` | Skips price-data freshness validation |

**Safety:** all flags default to `false` in `AppConfig`; only the harness
process turns them on. The harness also sets `VALIDATION_HARNESS_MODE=true`
for its process. That flag lets the SOL/USD price lookups fall back to
`SOL_USD_FALLBACK_DISPLAY` (default 200.0) when no canary quote is available.
The report records the state of all four flags.

## Usage

```bash
python -m helios.validation.main \
  --csv validation_pools.csv \
  --db-url "postgresql://user:pass@localhost:5432/helios_test" \
  --minutes 45
```

The pool CSV:

```csv
pool_address,creation_time,dex_type,exit_multiple
<pool-address-alpha>,2025-01-01T00:00:00Z,pumpswap,2.5
<pool-address-beta>,2025-01-02T00:00:00Z,raydium_cpmm,3.2
```

Options:

- `--skip-backfill` — skip phase 1 when the data already exists.
- `--skip-trading` — skip the phase 3 trading evaluation.
- `--output <path>` — write the JSON report to a file.
- `--log-level` — logging verbosity (DEBUG/INFO/WARNING/ERROR).

To test a model change:

```bash
# 1. Update model artifacts
# 2. Run harness with known pools
python -m helios.validation.main \
  --csv dev/data/golden_pools.csv \
  --db-url $TEST_DB \
  --output reports/model_v2_validation.json

# 3. Compare against baseline
```

To debug failed pools:

```bash
# Run with DEBUG logging
python -m helios.validation.main \
  --csv problem_pools.csv \
  --db-url $TEST_DB \
  --log-level DEBUG \
  --skip-trading  # Focus on data/prediction issues
```

## Reporting

- **Console:** a formatted report with the configuration flags, phase-by-phase
  results (✅/❌), the rejection breakdown with percentages, the acceptance
  criteria (AC-1, AC-2, AC-3) and an overall PASSED/FAILED status.
- **JSON:** metadata (timestamps, duration, configuration), phase validations
  with issue details, optional per-pool results and the rejection-reason
  breakdown.

## Acceptance criteria

| ID | Description | Check |
| :-- | :-- | :-- |
| AC-1 | All pools have timeseries data | `backfill_success == pools_processed` |
| AC-2 | Predictions generated for eligible pools | `predictions_generated > 0` |
| AC-3 | Trading decisions logged | `buy_signals + rejections > 0` |

## Behaviour

- **Database isolation:** the harness uses a separate test database, never
  production.
- **Idempotent:** backfill uses upserts, so reruns produce a consistent state.
- **Error handling:** a failure on one pool does not abort the run.
- **Performance:** about 10 minutes for 50 pools, excluding backfill network
  time.

## Troubleshooting

| Issue | Solution |
| :-- | :-- |
| "Pool not found in DB" | Backfill failed for that pool; check Helius RPC access |
| "Insufficient timeseries" | Increase `--minutes` or check the pool's age |
| "No predictions generated" | Check that model artifacts are available; review feature-builder errors |
| All trades rejected | Normal if the test pools are poor quality; check rejection_reasons |
