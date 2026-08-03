-- Migration: Add lifecycle_stage column to pool_timeseries
-- Created: 2025-01-06
-- Purpose: Add lifecycle stage tracking for efficient time-series queries
--
-- This migration adds a lifecycle_stage column to pool_timeseries to enable
-- efficient querying by pool maturity stage. The column stores numeric codes
-- representing the pool's lifecycle stage at the time of data collection.
--
-- IMPORTANT: This is a two-phase migration to ensure zero downtime:
-- Phase 1: Add nullable column (safe to run during operation)
-- Phase 2: Add constraints after backfill is verified

-- =============================================================================
-- PHASE 1: Add nullable column with documentation
-- =============================================================================
-- Safe to run during normal operation - does not block writes

ALTER TABLE pool_timeseries 
ADD COLUMN lifecycle_stage SMALLINT;

COMMENT ON COLUMN pool_timeseries.lifecycle_stage IS 
'Pool lifecycle stage at collection time: 1=ACTIVE, 2=EARLY_COOLDOWN, 3=LATE_COOLDOWN, 4=INACTIVE';

-- Add index for efficient querying by lifecycle stage
CREATE INDEX IF NOT EXISTS idx_pool_ts_stage_ts 
ON pool_timeseries (lifecycle_stage, timestamp DESC);

-- =============================================================================
-- PHASE 2: Add constraints after backfill verification
-- =============================================================================
-- Run ONLY after:
-- 1. Backfill script has completed successfully
-- 2. Health checks confirm >99% population
-- 3. New data collection is populating lifecycle_stage correctly

-- CAUTION: These statements will fail if any NULL values remain
-- Verify with: SELECT COUNT(*) FROM pool_timeseries WHERE lifecycle_stage IS NULL;

ALTER TABLE pool_timeseries 
ALTER COLUMN lifecycle_stage SET NOT NULL;

ALTER TABLE pool_timeseries 
ADD CONSTRAINT chk_lifecycle_stage CHECK (lifecycle_stage BETWEEN 1 AND 4);

-- =============================================================================
-- VERIFICATION QUERIES
-- =============================================================================

-- Check column exists and is properly typed
SELECT 
    column_name, 
    data_type, 
    is_nullable,
    column_default
FROM information_schema.columns 
WHERE table_name = 'pool_timeseries' 
AND column_name = 'lifecycle_stage';

-- Check constraint exists (run after Phase 2)
SELECT 
    constraint_name,
    constraint_type,
    check_clause
FROM information_schema.check_constraints 
WHERE constraint_name = 'chk_lifecycle_stage';

-- Verify data distribution
SELECT 
    lifecycle_stage,
    CASE lifecycle_stage
        WHEN 1 THEN 'ACTIVE'
        WHEN 2 THEN 'EARLY_COOLDOWN' 
        WHEN 3 THEN 'LATE_COOLDOWN'
        WHEN 4 THEN 'INACTIVE'
        ELSE 'UNKNOWN'
    END as stage_name,
    COUNT(*) as row_count,
    ROUND(COUNT(*) * 100.0 / SUM(COUNT(*)) OVER (), 2) as percentage
FROM pool_timeseries 
WHERE lifecycle_stage IS NOT NULL
GROUP BY lifecycle_stage 
ORDER BY lifecycle_stage;

-- Check for any remaining NULL values (should be 0 after backfill)
SELECT 
    COUNT(*) as total_rows,
    COUNT(lifecycle_stage) as populated_rows,
    COUNT(*) - COUNT(lifecycle_stage) as null_rows,
    ROUND(((COUNT(*) - COUNT(lifecycle_stage))::numeric / COUNT(*) * 100), 2) as null_percentage
FROM pool_timeseries;

-- Test index performance
EXPLAIN (ANALYZE, BUFFERS) 
SELECT pool_address, timestamp, liquidity_usd 
FROM pool_timeseries 
WHERE lifecycle_stage = 1 
ORDER BY timestamp DESC 
LIMIT 100;

-- =============================================================================
-- ROLLBACK PROCEDURES (if needed)
-- =============================================================================

-- To rollback Phase 2 constraints:
-- ALTER TABLE pool_timeseries DROP CONSTRAINT IF EXISTS chk_lifecycle_stage;
-- ALTER TABLE pool_timeseries ALTER COLUMN lifecycle_stage DROP NOT NULL;

-- To rollback Phase 1 (DESTRUCTIVE - will lose data):
-- DROP INDEX IF EXISTS idx_pool_ts_stage_ts;
-- ALTER TABLE pool_timeseries DROP COLUMN IF EXISTS lifecycle_stage;

-- =============================================================================
-- DEPLOYMENT CHECKLIST
-- =============================================================================

/*
Pre-deployment:
□ Verify db_setup.py includes lifecycle_stage column definition
□ Verify collector_module.py populates lifecycle_stage for new rows
□ Test backfill script in development environment
□ Confirm health check monitoring is active

Phase 1 Deployment:
□ Run Phase 1 SQL (safe during operation)
□ Verify column exists with verification queries
□ Deploy updated collector code that populates lifecycle_stage
□ Monitor for any errors in pipeline logs

Backfill Process:
□ Run backfill script with --dry-run first
□ Execute actual backfill: python scripts/backfill_lifecycle_stage.py
□ Monitor health check alerts for population issues
□ Verify data distribution looks reasonable

Phase 2 Deployment:
□ Confirm NULL count is 0 or near-0
□ Run Phase 2 SQL to add constraints
□ Verify constraints exist with verification queries
□ Test query performance with new index

Post-deployment:
□ Monitor continuous runner health checks
□ Verify no Telegram alerts about lifecycle_stage issues
□ Performance test queries using lifecycle_stage filtering
*/