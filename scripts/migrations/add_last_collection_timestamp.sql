-- Migration script: add_last_collection_timestamp.sql
ALTER TABLE pools 
ADD COLUMN IF NOT EXISTS last_collection_ts TIMESTAMP WITH TIME ZONE;

-- Backfill with reasonable defaults to prevent collection spike on first run
UPDATE pools 
SET last_collection_ts = CASE
    WHEN status = 'ACTIVE' THEN NOW() - INTERVAL '15 seconds'
    WHEN status = 'EARLY_COOLDOWN' THEN NOW() - INTERVAL '60 seconds'
    WHEN status = 'LATE_COOLDOWN' THEN NOW() - INTERVAL '300 seconds'
    ELSE NOW()
END
WHERE last_collection_ts IS NULL;

-- Index can be added later if needed for dashboards
-- CREATE INDEX idx_pools_last_collection_ts ON pools(last_collection_ts);