---
id: 88ee0786149c4448
alias: "material ice thunder circle session catch"
kind: runbook
title: "Running Validation Harness for Pre-Production Testing"
created: 2025-12-11
updated: '2026-12-01'
doc_status: final

links:
  - rel: see_also
    id: 386e3a5f17774a06
    note: "KB: Validation Harness"

anchors:
  - id: 2d9f4e6a8c1b3d7e
    key: procedure
    heading: "Run it"
  - id: 8b3d5f2a9e6c1d4a
    key: verification
    heading: "Expected output"
  - id: 4e7d1a5b9c2f8d3e
    key: troubleshooting
    heading: "Troubleshooting"
---

# Validation harness pre-production testing

The validation harness tests the full Helios pipeline (data → prediction →
trading). Run it before production deployments or after significant changes,
in local and staging environments with test databases.

> [!WARNING]
> Never run the harness against the production database.

## When to use

- Before production deployments of the prediction or trading services.
- After ML model retraining, to verify behaviour changes.
- When modifying filtering logic (scam filters, liquidity thresholds).
- For regression testing with known pool sets.

## Runtime canon (as of 2026-05)

Runtime canon as of 2026-05 (update this table if the runtime drifts):

| Area | Canon |
| :-- | :-- |
| Frontier runtime | No-FAISS XGB-040 lane (`frontier_model_xgb_buy_v1` + `frontier_threshold_gate_xgb_raw_balanced_040_v1`). Set `FRONTIER_RUNTIME_FAMILY=legacy_prediction_set` (default) or `frozen_t2_binary` per ADR-166 to validate the staged sibling. |
| Live entry contract | `buy_prediction_set==[1]` AND `entry_liquidity_usd>=5000` |
| S1 exit defaults | `4x + 6h` direct (ADR-163); `TRADING_USE_LEGACY_EXIT_ENRICHMENT=false` |
| Scam-gate predicates | `SCAM_GATE_ENABLED=false` is the serving default (ADR-165); evidence writing is always on |

## Preconditions

- A Python 3.11 environment with dependencies installed.
- A test PostgreSQL database with the current schema.
- A Helius API key with sufficient credits.
- ML model artifacts in the configured path.

## Preparation

1. Set up the environment:

```bash
cd <repo-root>
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

2. Check the test database and apply pending migrations:

```bash
# Verify test database is accessible
psql $TEST_DATABASE_URL -c "SELECT COUNT(*) FROM pools"

# Apply any pending migrations
alembic upgrade head
```

3. Create a CSV with the test pools:

```csv
pool_address,creation_time,dex_type,exit_multiple
<pool-address-alpha>,2025-01-01T00:00:00Z,pumpswap,2.5
<pool-address-beta>,2025-01-02T00:00:00Z,raydium_cpmm,3.2
```

## Run it

Choose one of three modes.

### Full validation (recommended)

```bash
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "postgresql://user:pass@localhost:5432/helios_test" \
  --minutes 45 \
  --output reports/validation_$(date +%Y%m%d_%H%M%S).json \
  --log-level INFO
```

### Quick check (skip backfill)

```bash
# If pools already have data in test DB
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "$TEST_DATABASE_URL" \
  --skip-backfill \
  --output reports/quick_validation.json
```

### Data and prediction only

```bash
# Focus on data pipeline and ML, skip trading
python -m helios.validation.main \
  --csv dev/data/validation_pools.csv \
  --db-url "$TEST_DATABASE_URL" \
  --skip-trading \
  --minutes 30
```

The harness sets `VALIDATION_HARNESS_MODE=true` automatically. For its own
process it also sets these freshness bypasses to `true`, so historical pools
pass the live freshness guards, and records all four flags in the report:

- `SKIP_PREDICTION_TIME_WINDOW`
- `SKIP_LIQUIDITY_FRESHNESS_CHECK`
- `SKIP_PRICE_FRESHNESS_CHECK`

A value already set in the shell or in `.env` takes precedence. To keep one
guard on during a run, export that flag as `false`.

## Expected output

The console report looks like this:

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

The run succeeds when:

- all phases show `✅` (unless skipped);
- AC-1 through AC-3 pass in the validation criteria;
- some buy signals are generated (unless you are intentionally testing poor
  pools);
- rejection reasons are sensible (e.g. `prediction_set_reject`,
  `insufficient_liquidity`).

Review the JSON report for detailed results:

```bash
# Check detailed results
jq '.summary' reports/validation_*.json
jq '.phase_validations[] | select(.passed==false)' reports/validation_*.json
```

## Troubleshooting

| Symptom | Action |
| :-- | :-- |
| `ModuleNotFoundError: No module named 'dotenv'` | Activate the virtual environment: `source .venv/bin/activate` |
| `Database URL appears to be production!` | Use a test database URL, not production. |
| `Pool not found in DB` errors | Check that the Helius API key is valid and has credits. |
| `No predictions generated` | Verify that model artifacts exist in the `MODEL_DIR` path. |
| All trades rejected as `stale_liquidity_data` | The report shows `SKIP_LIQUIDITY_FRESHNESS_CHECK` as `false`: the shell or `.env` sets it. Unset it or set it to `true`. |
| `psycopg2.OperationalError` | The test database is not accessible; check the connection string. |

For detailed troubleshooting, run in debug mode:

```bash
python -m helios.validation.main \
  --csv problem_pool.csv \
  --db-url "$TEST_DATABASE_URL" \
  --log-level DEBUG \
  --minutes 60  # Longer window for more data
```

## After the run

After a successful run:

1. Save the report for comparison:
   `cp reports/validation_*.json reports/baseline_YYYYMMDD.json`
2. Document findings if behaviour changed from the baseline.
3. Proceed with deployment if all criteria pass.

After a failed run:

1. Review the phase validations to identify which phase failed.
2. Check `rejection_breakdown` in the JSON report for unexpected patterns.
3. Examine the logs at DEBUG level for the root cause.
4. Fix the issues and re-run validation.
5. Do not deploy until validation passes.

## Clean up

Optionally, clear test data to reset the test database between runs:

```sql
-- If you want to reset test DB between runs
DELETE FROM predictions_outbox WHERE created_at > NOW() - INTERVAL '1 day';
DELETE FROM pool_timeseries WHERE timestamp > NOW() - INTERVAL '1 day';
DELETE FROM volume_windows_15s WHERE window_start > NOW() - INTERVAL '1 day';
```

Archive successful validation reports for regression testing:

```bash
mkdir -p reports/archive/$(date +%Y%m)
mv reports/validation_*.json reports/archive/$(date +%Y%m)/
```

## Quick reference

Minimal command:

```bash
python -m helios.validation.main --csv pools.csv --db-url "$TEST_DATABASE_URL"
```

Full command with all options:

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
