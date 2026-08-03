---
id: 88ee0786149c4448
alias: "material ice thunder circle session catch"
kind: runbook
title: "Running Validation Harness for Pre-Production Testing"
created: 2025-12-11
updated: 2026-08-03
doc_status: final

links:
  - rel: see_also
    id: 386e3a5f17774a06
    note: "KB: Validation Harness"

anchors:
  - id: 2d9f4e6a8c1b3d7e
    key: procedure
    heading: "3. Procedure"
  - id: 8b3d5f2a9e6c1d4a
    key: verification
    heading: "4. Verification"
  - id: 4e7d1a5b9c2f8d3e
    key: troubleshooting
    heading: "5. Troubleshooting"
---

# Runbook – Validation Harness Pre-Production Testing

## 0. Overview

**Summary:**  
Run the validation harness to test the full Helios pipeline (data → prediction → trading) before production deployments or after significant changes.

**Scope:**  
Local and staging environments with test databases. Never run against production database.

**Current canon** (as of 2026-05; update if drift):
- Frontier runtime: no-FAISS XGB-040 lane (`frontier_model_xgb_buy_v1` + `frontier_threshold_gate_xgb_raw_balanced_040_v1`); set `FRONTIER_RUNTIME_FAMILY=legacy_prediction_set` (default) or `frozen_t2_binary` per ADR-166 to validate the staged sibling.
- Live entry contract: `buy_prediction_set==[1]` AND `entry_liquidity_usd>=5000`.
- S1 exit defaults: `4x + 6h` direct (ADR-163); `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false`.
- Scam-gate predicates: `SCAM_GATE_ENABLED=false` is the serving default (ADR-165); evidence writing is always on.

**Prerequisites:**  
- Python 3.11 environment with dependencies installed
- Test PostgreSQL database with current schema
- Helius API key with sufficient credits
- ML model artifacts in configured path

---

## 1. When to Use

Run validation harness:
- **Before production deployments** of prediction or trading services
- **After ML model retraining** to verify behavior changes
- **When modifying filtering logic** (scam filters, liquidity thresholds)
- **For regression testing** with known pool sets

---

## 2. Preparation

### Step 1: Environment Setup
```bash
cd <repo-root>
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

### Step 2: Test Database
```bash
# Verify test database is accessible
psql $TEST_DATABASE_URL -c "SELECT COUNT(*) FROM pools"

# Apply any pending migrations
alembic upgrade head
```

### Step 3: Prepare Pool CSV
Create a CSV with test pools:
```csv
pool_address,creation_time,dex_type,exit_multiple
<pool-address-alpha>,2025-01-01T00:00:00Z,pumpswap,2.5
<pool-address-beta>,2025-01-02T00:00:00Z,raydium_cpmm,3.2
```

---

## 3. Procedure

### Option A: Full Validation (Recommended)
```bash
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "postgresql://user:pass@localhost:5432/helios_test" \
  --minutes 45 \
  --output reports/validation_$(date +%Y%m%d_%H%M%S).json \
  --log-level INFO
```

### Option B: Quick Check (Skip Backfill)
```bash
# If pools already have data in test DB
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "$TEST_DATABASE_URL" \
  --skip-backfill \
  --output reports/quick_validation.json
```

### Option C: Data & Prediction Only
```bash
# Focus on data pipeline and ML, skip trading
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "$TEST_DATABASE_URL" \
  --skip-trading \
  --minutes 30
```

---

## 4. Verification

### Expected Console Output
```
================================================================================
VALIDATION HARNESS REPORT
================================================================================
...
PHASE VALIDATIONS
----------------------------------------
  ✅ Backfill: 10/10 checks passed
  ✅ Predictions: 5/5 checks passed  
  ✅ Trading Evaluation: 2/2 checks passed
...
OVERALL STATUS
----------------------------------------
  ✅ PASSED
```

### Success Criteria
1. **All phases show ✅** (unless skipped)
2. **AC-1 through AC-3 pass** in validation criteria
3. **Some buy signals generated** (unless intentionally testing poor pools)
4. **Rejection reasons are sensible** (e.g., below_ml_threshold, insufficient_liquidity)

### Review JSON Report
```bash
# Check detailed results
jq '.summary' reports/validation_*.json
jq '.phase_validations[] | select(.passed==false)' reports/validation_*.json
```

---

## 5. Troubleshooting

### Common Issues & Solutions

| Issue | Solution |
|-------|----------|
| `ModuleNotFoundError: No module named 'dotenv'` | Activate virtual environment: `source .venv/bin/activate` |
| `Database URL appears to be production!` | Use test database URL, not production |
| `Pool not found in DB` errors | Check Helius API key is valid and has credits |
| `No predictions generated` | Verify model artifacts exist in `MODEL_DIR` path |
| All trades rejected as `stale_liquidity_data` | Validation harness mode not activated, check config |
| `psycopg2.OperationalError` | Test database not accessible, check connection string |

### Debug Mode
For detailed troubleshooting:
```bash
python -m helios.validation.main \
  --csv problem_pool.csv \
  --db-url "$TEST_DATABASE_URL" \
  --log-level DEBUG \
  --minutes 60  # Longer window for more data
```

---

## 6. Post-Run Actions

### Successful Run
1. **Save report** for comparison: `cp reports/validation_*.json reports/baseline_YYYYMMDD.json`
2. **Document findings** if behavior changed from baseline
3. **Proceed with deployment** if all criteria pass

### Failed Run  
1. **Review phase validations** to identify which phase failed
2. **Check rejection_reasons** for unexpected patterns
3. **Examine logs** at DEBUG level for root cause
4. **Fix issues** and re-run validation
5. **Do not deploy** until validation passes

---

## 7. Clean Up

### Optional: Clear Test Data
```sql
-- If you want to reset test DB between runs
DELETE FROM predictions_outbox WHERE created_at > NOW() - INTERVAL '1 day';
DELETE FROM pool_timeseries WHERE timestamp > NOW() - INTERVAL '1 day';
DELETE FROM volume_windows_15s WHERE window_start > NOW() - INTERVAL '1 day';
```

### Keep Validation Reports
Archive successful validation reports for regression testing:
```bash
mkdir -p reports/archive/$(date +%Y%m)
mv reports/validation_*.json reports/archive/$(date +%Y%m)/
```

---

## 8. Quick Reference

### Minimal Command
```bash
python -m helios.validation.main --csv pools.csv --db-url $TEST_DB
```

### Full Command with All Options
```bash
python -m helios.validation.main \
  --csv validation_pools.csv \
  --db-url "postgresql://..." \
  --minutes 45 \
  --skip-backfill \
  --skip-trading \
  --output report.json \
  --log-level DEBUG
```

### Environment Variables Set Automatically
- `VALIDATION_HARNESS_MODE=true`
- `SKIP_PREDICTION_TIME_WINDOW=true`
- `SKIP_LIQUIDITY_FRESHNESS_CHECK=true`
- `SKIP_PRICE_FRESHNESS_CHECK=true`
