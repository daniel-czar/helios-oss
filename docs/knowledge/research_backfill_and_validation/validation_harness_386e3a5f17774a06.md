---
id: 386e3a5f17774a06
kind: kb
title: "Validation Harness — Full-Stack Pre-Production Testing"
created: 2025-12-11
updated: 2026-05-04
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
    heading: "2. Architecture"
  - id: 6f8e9d2c1a5b4e7d
    key: bypass-flags
    heading: "3. Bypass Flags"
---

# Knowledge Base – Validation Harness

## 0. Overview

**Summary:**  
The Validation Harness is a CLI tool that validates the entire Helios pipeline (backfill → prediction → trading) against a test database using real blockchain data, providing comprehensive reporting on system behavior without relying on mocks.

**Scope:**  
Covers the validation harness module (`helios.validation`), bypass flags for time-based guards, and the three-phase orchestration pattern.

For AMM venue validation policy, treat the harness as one intentional rerun
surface for pre-production certification rather than as a recurring
production-startup gate. The detailed operator policy is not distributed.

---

## 1. Definitions & Terminology

- **Validation Harness** — Pre-production testing tool that exercises the full pipeline with real data
- **Bypass Flags** — Configuration switches that disable time-based guards for historical data testing
- **Three-Phase Orchestration** — Sequential execution pattern: Backfill → Prediction → Trading
- **Phase Validation** — Post-phase checks that verify expected database state and outputs

---

## 2. Architecture

The validation harness operates in three sequential phases:

```
Phase 1: BACKFILL (optional)
├─ Uses existing BackfillOrchestrator
├─ Fetches real blockchain data via Helius RPC
└─ Validates: pools exist, timeseries data sufficient

Phase 2: PREDICTIONS  
├─ Direct invocation of PredictionEngine (bypasses workers)
├─ Generates frontier (T+15m) and exit (T+30m) predictions
└─ Validates: predictions generated for all eligible pools

Phase 3: TRADING (optional)
├─ Runs DecisionAndRiskEngine in dry-run mode
├─ Evaluates each prediction for buy/reject decision
└─ Validates: decisions logged with rejection reasons
```

**Key Design Decision:** Direct invocation over worker simulation for determinism and speed.

---

## 3. Bypass Flags

When `VALIDATION_HARNESS_MODE=true`, the following guards are bypassed:

| Flag | Location | Effect |
|------|----------|---------|
| `SKIP_PREDICTION_TIME_WINDOW` | `database/prediction.py` | Ignores created_time bounds in candidate queries |
| `SKIP_LIQUIDITY_FRESHNESS_CHECK` | `trading/engine.py` | Bypasses liquidity data staleness rejection |
| `SKIP_PRICE_FRESHNESS_CHECK` | `trading/tasks/monitor.py` | Skips price data freshness validation |

**Safety:** All flags default to `false`, master flag logs warning when enabled.

---

## 4. Usage

### Basic Command
```bash
python -m helios.validation.main \
  --csv validation_pools.csv \
  --db-url "postgresql://user:pass@localhost:5432/helios_test" \
  --minutes 45
```

### CSV Format
```csv
pool_address,creation_time,dex_type,exit_multiple
<pool-address-alpha>,2025-01-01T00:00:00Z,pumpswap,2.5
<pool-address-beta>,2025-01-02T00:00:00Z,raydium_cpmm,3.2
```

### Command Options
- `--skip-backfill` — Skip Phase 1 if data already exists
- `--skip-trading` — Skip Phase 3 trading evaluation  
- `--output <path>` — Write JSON report to file
- `--log-level` — Set logging verbosity (DEBUG/INFO/WARNING/ERROR)

---

## 5. Reporting

### Console Output
Rich formatted report with:
- Configuration flags display
- Phase-by-phase validation results (✅/❌)
- Rejection breakdown with percentages
- Acceptance criteria evaluation (AC-1, AC-2, AC-3)
- Overall PASSED/FAILED status

### JSON Output
Structured report containing:
- Metadata (timestamps, duration, configuration)
- Phase validations with issue details
- Per-pool results (optional)
- Rejection reasons breakdown

---

## 6. Validation Criteria

The harness checks three acceptance criteria:

| ID | Description | Check |
|----|-------------|-------|
| AC-1 | All pools have timeseries data | `backfill_success == pools_processed` |
| AC-2 | Predictions generated for eligible pools | `predictions_generated > 0` |
| AC-3 | Trading decisions logged | `buy_signals + rejections > 0` |

---

## 7. Common Patterns

### Testing Model Changes
```bash
# 1. Update model artifacts
# 2. Run harness with known pools
python -m helios.validation.main \
  --csv dev/data/golden_pools.csv \
  --db-url $TEST_DB \
  --output reports/model_v2_validation.json

# 3. Compare against baseline
```

### Debugging Failed Pools
```bash
# Run with DEBUG logging
python -m helios.validation.main \
  --csv problem_pools.csv \
  --db-url $TEST_DB \
  --log-level DEBUG \
  --skip-trading  # Focus on data/prediction issues
```

---

## 8. Troubleshooting

| Issue | Solution |
|-------|----------|
| "Pool not found in DB" | Backfill failed for that pool, check Helius RPC access |
| "Insufficient timeseries" | Increase `--minutes` parameter or check pool age |
| "No predictions generated" | Check model artifacts are available, review feature builder errors |
| All trades rejected | Normal if test pools are poor quality; check rejection_reasons |

---

## 9. Implementation Notes

- **Database Isolation:** Uses separate test database, never production
- **Idempotent:** Backfill uses upserts, reruns produce consistent state
- **Error Handling:** Individual pool failures don't abort entire run
- **Performance:** ~10 minutes for 50 pools (excluding backfill network time)
